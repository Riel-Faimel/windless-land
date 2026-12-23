"""Modern PySide6 desktop view for the adventure world-generation prototype."""

from __future__ import annotations

import html
import math
import queue
import sys
import threading
import time
from pathlib import Path
from typing import TYPE_CHECKING

from PySide6.QtCore import QPointF, QRect, QRectF, QSize, Qt, QTimer, Signal
from PySide6.QtGui import (
    QAction,
    QBrush,
    QColor,
    QFont,
    QFontDatabase,
    QFontMetrics,
    QIcon,
    QImage,
    QKeySequence,
    QLinearGradient,
    QPainter,
    QPainterPath,
    QPalette,
    QPen,
    QPixmap,
    QRadialGradient,
)
from PySide6.QtWidgets import (
    QApplication,
    QDialog,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMainWindow,
    QMessageBox,
    QPushButton,
    QTextBrowser,
    QVBoxLayout,
    QWidget,
)

from .body import SLEEP_MIN_GAME_HOURS
from .client import (
    MAX_CHAT_MESSAGES,
    MAP_VIEW_MAX_HEIGHT,
    MAP_VIEW_MAX_WIDTH,
    account_error_text,
)
from .errors import WorldError
from .client_session import ClientSession
from .inventory import (
    BACKPACK_SIZE,
    FLOWER_ITEM_ID,
    HAND_SIZE,
    RASPBERRY_ITEM_ID,
    empty_inventory,
    item_name,
    normalize_inventory,
)
from .solar import SolarSnapshot
from .sprites import load_structure_pixmaps, load_terrain_pixmaps
from .structures.palette import (
    FLOOR_KIND,
    FLOOR_VARIANTS,
    PILLAR_KIND,
    PILLAR_VARIANTS,
    RUBBLE_KIND,
    RUBBLE_VARIANTS,
    WALL_KIND,
    WALL_VARIANTS,
)
from .terrain import CHUNK_SIZE, VARIANTS_PER_TERRAIN, get_generator_appearance

if TYPE_CHECKING:
    from .client import RemoteWorld

CELL_SIZE = 30
#: Number of rendered image variants for each default structure block.
_STRUCTURE_VARIANTS = {
    WALL_KIND: WALL_VARIANTS,
    PILLAR_KIND: PILLAR_VARIANTS,
    FLOOR_KIND: FLOOR_VARIANTS,
    RUBBLE_KIND: RUBBLE_VARIANTS,
}
#: Compact M-map marker name for each structure kind.
_STRUCTURE_MAP_MARKERS = {
    WALL_KIND: "structure_wall",
    PILLAR_KIND: "structure_pillar",
    FLOOR_KIND: "structure_floor",
    RUBBLE_KIND: "structure_rubble",
}
WINDOW_TITLE = "冒险世界"
HINT_TEXT = (
    "方向键 / WASD 移动 · E 采集 · F / Ctrl+F 使用 · 1-3 / Ctrl+1-3 选槽 · "
    "R 休息（篝火旁） · Ctrl+R 睡眠（至少 4 游戏小时，4 分钟；"
    "睡满后按 Ctrl+R 醒来，精力恢复强） · H 身体 · Tab / I 背包 · "
    "Enter 聊天 · M 地图 · C 区块边界 · F1 帮助"
)
INVENTORY_SLOT_SIZE = 42
INVENTORY_SLOT_GAP = 5
INVENTORY_SLOT_MARGIN = 8
INVENTORY_COLUMNS = 9
INVENTORY_NAME_FONT_PIXELS = 8
WALK_ANIM_BASE_SECONDS = 0.12
WALK_ANIM_SECONDS_PER_CELL = 0.035
WALK_ANIM_MAX_SECONDS = 0.55
WALK_ANIM_HOLD_SECONDS = 0.05
WALK_ANIM_FADE_IN_SECONDS = 0.03
WALK_ANIM_FADE_OUT_SECONDS = 0.06
WALK_ANIM_CYCLE_RADIANS_PER_SECOND = 2.0 * math.pi * 4.2
WALK_ANIM_FRAME_MS = 16
AMBIENT_ANIM_FRAME_MS = 60

CANVAS_BACKGROUND = QColor("#07100b")
CHUNK_LINE_COLOR = QColor(170, 220, 190, 55)
CHUNK_LABEL_BACKGROUND = QColor(7, 14, 10, 190)
CHUNK_LABEL_BORDER = QColor(170, 220, 190, 55)
CHUNK_LABEL_TEXT = QColor(188, 220, 198, 230)

#: Cold blue-grey night tint (a harsh, dusty wasteland night) drawn per column.
SOLAR_NIGHT_TINT_RGB = (14, 22, 40)
#: Peak night alpha; low enough to keep sprites, name tags and bubbles readable.
SOLAR_NIGHT_TINT_MAX_ALPHA = 128
#: Number of stops in each horizontal night-tint gradient.
SOLAR_TINT_STOPS = 28
#: Dedicated wall-clock refresh so solar UI updates without revision changes.
SOLAR_REFRESH_MS = 500
SOLAR_PERIOD_LABELS = {"day": "昼", "twilight": "暮", "night": "夜"}
SOLAR_CHIP_TOOLTIP = (
    "本地太阳时：由经度、纬度与世界时刻推算；每个宏观区域列（1024 格）= 15° 经度 = 1 太阳时，"
    "24 个这样的列绕行一周；一昼夜为 24 分钟。不同经度的本地时间自然不同。"
    "纬度由世界种子的纬度布局和 y 推导（y 越小越北）；黄赤交角 23.44°、一年 365.2422 个游戏日，"
    "季节由世界时刻推导（0 = 北半球春分），两者都不存档。"
)


def solar_chip_tooltip(snapshot: SolarSnapshot) -> str:
    """Return the top-bar solar tooltip with this sample's latitude/season."""
    return (
        SOLAR_CHIP_TOOLTIP
        + f"\n当前位置：纬度 {snapshot.latitude_degrees:.1f}°，"
        f"太阳赤纬 {snapshot.declination_degrees:+.1f}°，"
        f"昼长 {snapshot.day_length_hours:.1f} 小时（太阳高度 0° 的地平线交点）。"
    )


def solar_tint_alpha(daylight: float) -> int:
    """Map smooth daylight in [0, 1] to night tint alpha (0 at full day)."""
    try:
        value = float(daylight)
    except (TypeError, ValueError):
        return 0
    if not math.isfinite(value):
        return 0
    value = max(0.0, min(1.0, value))
    return int(round(SOLAR_NIGHT_TINT_MAX_ALPHA * (1.0 - value)))


def solar_tint_stops(
    snapshot: SolarSnapshot | None,
    left_x: float,
    right_x: float,
    *,
    stops: int = SOLAR_TINT_STOPS,
) -> list[tuple[float, int]]:
    """Return (gradient position, alpha) pairs across visible world columns.

    Each stop resamples the same snapshot epoch at its own world x, so the
    gradient is a per-column local solar evaluation, not a global day flag.
    """
    if not isinstance(snapshot, SolarSnapshot):
        return []
    count = max(2, int(stops))
    span = float(right_x) - float(left_x)
    result: list[tuple[float, int]] = []
    for index in range(count):
        position = index / (count - 1)
        sample = snapshot.sample_at(float(left_x) + span * position)
        result.append((position, solar_tint_alpha(sample.daylight)))
    return result


def solar_tint_gradient(
    snapshot: SolarSnapshot | None,
    left_x: float,
    right_x: float,
    left_pixel: float,
    right_pixel: float,
    *,
    stops: int = SOLAR_TINT_STOPS,
) -> QLinearGradient | None:
    """Build a horizontal night-tint gradient, or None when fully daylight."""
    pairs = solar_tint_stops(snapshot, left_x, right_x, stops=stops)
    if not pairs or all(alpha == 0 for _, alpha in pairs):
        return None
    gradient = QLinearGradient(
        QPointF(left_pixel, 0.0), QPointF(right_pixel, 0.0)
    )
    for position, alpha in pairs:
        gradient.setColorAt(position, QColor(*SOLAR_NIGHT_TINT_RGB, alpha))
    return gradient


class _SolarUiClock:
    """Advance a server SolarSnapshot with elapsed local monotonic time.

    The server snapshot's epoch is the authoritative base. Between view
    responses the UI keeps local clocks and daylight moving by anchoring the
    first observation of a snapshot object to the monotonic clock and
    resuming from that epoch afterwards, without waiting for a network update.
    """

    __slots__ = ("_source", "_started_at")

    def __init__(self) -> None:
        self._source: SolarSnapshot | None = None
        self._started_at = 0.0

    def now(
        self,
        source: SolarSnapshot | None,
        *,
        monotonic: float | None = None,
    ) -> SolarSnapshot | None:
        if not isinstance(source, SolarSnapshot):
            self._source = None
            return None
        current = time.monotonic() if monotonic is None else float(monotonic)
        if source is not self._source:
            self._source = source
            self._started_at = current
        elapsed = max(0.0, current - self._started_at)
        return self._source.advance(elapsed)


DIRECTIONS = {
    Qt.Key.Key_Left: (-1, 0),
    Qt.Key.Key_Right: (1, 0),
    Qt.Key.Key_Up: (0, -1),
    Qt.Key.Key_Down: (0, 1),
    Qt.Key.Key_A: (-1, 0),
    Qt.Key.Key_D: (1, 0),
    Qt.Key.Key_W: (0, -1),
    Qt.Key.Key_S: (0, 1),
}

_MOVE_BLOCKING_MODIFIERS = (
    Qt.KeyboardModifier.ControlModifier
    | Qt.KeyboardModifier.AltModifier
    | Qt.KeyboardModifier.MetaModifier
)
#: Retry period while a held direction is blocked by a movable actor.
MOVE_BLOCKED_RETRY_MS = 160


def _normalize_walk_scale(value: object) -> float:
    """Coerce a walk animation scale to a safe value (at least 1.0)."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return 1.0
    scale = float(value)
    if not math.isfinite(scale) or scale < 1.0:
        return 1.0
    return scale


def _path_cells(
    start: tuple[int, int],
    end: tuple[int, int],
) -> tuple[tuple[int, int], ...]:
    """Return ``start``, every traversed cell and ``end`` on a straight grid line.

    The path advances one cell at a time along the dominant axis, matching the
    unit-step movement model (including diagonal steps). Both endpoints are
    included, and a start equal to the end yields a single cell.
    """
    start_x, start_y = int(start[0]), int(start[1])
    end_x, end_y = int(end[0]), int(end[1])
    delta_x = end_x - start_x
    delta_y = end_y - start_y
    distance = max(abs(delta_x), abs(delta_y))
    if distance == 0:
        return ((start_x, start_y),)
    return tuple(
        (
            start_x + round(delta_x * step / distance),
            start_y + round(delta_y * step / distance),
        )
        for step in range(distance + 1)
    )


def _entity_identity(entity: object) -> str:
    value = getattr(entity, "entity_id", None)
    if value is None:
        value = getattr(entity, "id", "")
    return str(value)


def _creature_identity(creature: object) -> str:
    value = getattr(creature, "creature_id", None)
    if value is None:
        value = getattr(creature, "id", "")
    return str(value)


def _stable_phase(value: str) -> float:
    """A deterministic animation phase (radians) from an id string."""
    acc = 2166136261
    for ch in value:
        acc ^= ord(ch)
        acc = (acc * 16777619) & 0xFFFFFFFF
    return (acc % 6283) / 1000.0


def _motion_progress(motion: object | None, now: float) -> float:
    if motion is None:
        return 0.0
    duration = float(getattr(motion, "duration", 0.0))
    if duration <= 0.0:
        return 0.0
    started_at = float(getattr(motion, "started_at", now))
    return max(0.0, min(1.0, (now - started_at) / duration))


def apply_dark_theme(app: QApplication) -> None:
    app.setStyle("Fusion")
    app.setFont(QFont("Segoe UI", 10))
    palette = QPalette()
    palette.setColor(QPalette.ColorRole.Window, QColor("#0b120e"))
    palette.setColor(QPalette.ColorRole.WindowText, QColor("#d8e4db"))
    palette.setColor(QPalette.ColorRole.Base, QColor("#0d1510"))
    palette.setColor(QPalette.ColorRole.AlternateBase, QColor("#121d16"))
    palette.setColor(QPalette.ColorRole.ToolTipBase, QColor("#1b2a21"))
    palette.setColor(QPalette.ColorRole.ToolTipText, QColor("#e5f0e7"))
    palette.setColor(QPalette.ColorRole.Text, QColor("#d8e4db"))
    palette.setColor(QPalette.ColorRole.Button, QColor("#16231c"))
    palette.setColor(QPalette.ColorRole.ButtonText, QColor("#d8e4db"))
    palette.setColor(QPalette.ColorRole.BrightText, QColor("#ff7b7b"))
    palette.setColor(QPalette.ColorRole.Highlight, QColor("#2f6e4d"))
    palette.setColor(QPalette.ColorRole.HighlightedText, QColor("#f4fff8"))
    palette.setColor(QPalette.ColorRole.PlaceholderText, QColor("#73877a"))
    app.setPalette(palette)


def _paint_logo(painter: QPainter, size: float) -> None:
    painter.save()
    painter.scale(size / 36.0, size / 36.0)
    rect = QRectF(1, 1, 34, 34)
    gradient = QLinearGradient(rect.topLeft(), rect.bottomRight())
    gradient.setColorAt(0.0, QColor("#5fd39b"))
    gradient.setColorAt(0.55, QColor("#3c9c74"))
    gradient.setColorAt(1.0, QColor("#1e5f47"))
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(QBrush(gradient))
    painter.drawRoundedRect(rect, 11, 11)

    star = QPainterPath()
    star.moveTo(18, 7.2)
    star.quadTo(19.5, 16.2, 28.5, 18)
    star.quadTo(19.5, 19.8, 18, 28.8)
    star.quadTo(16.5, 19.8, 7.5, 18)
    star.quadTo(16.5, 16.2, 18, 7.2)
    painter.setBrush(QColor(246, 255, 249, 235))
    painter.drawPath(star)
    painter.setBrush(QColor("#ffd27d"))
    painter.drawEllipse(QPointF(18, 18), 1.9, 1.9)
    painter.restore()


def logo_icon(size: int = 64) -> QIcon:
    pixmap = QPixmap(size, size)
    pixmap.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    _paint_logo(painter, size)
    painter.end()
    return QIcon(pixmap)


class LogoWidget(QWidget):
    """A compact compass-star mark for the top bar."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setFixedSize(36, 36)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)

    def paintEvent(self, event) -> None:  # noqa: N802 - Qt API name
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        _paint_logo(painter, 36)
        painter.end()


_INVENTORY_CONTAINER_LABELS = {
    "right_hand": "右手",
    "left_hand": "左手",
    "backpack": "背包",
}
_HAND_SIDES_BY_CONTAINER = {"right_hand": "right", "left_hand": "left"}
_HAND_CONTAINERS = {"right": "right_hand", "left": "left_hand"}
_HAND_LABELS = {"right": "右手", "left": "左手"}


class InventoryWidget(QWidget):
    """Painted hand/backpack slots.

    ``right_hand`` / ``left_hand`` are the two server hand containers (three
    slots each) and ``backpack`` keeps the original 9x3 grid.  The widget never
    edits the inventory itself. It shows the authoritative client-side copy and
    emits :attr:`slotClicked` when a slot is pressed; the window turns two
    clicks into an ``inventory_move`` command. It takes no keyboard focus, so
    clicking a slot never steals WASD/arrow movement.
    """

    slotClicked = Signal(str, int)

    def __init__(self, container: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        if container not in _INVENTORY_CONTAINER_LABELS:
            raise ValueError(f"unknown inventory container {container!r}")
        self.container = container
        self._is_hand = container in _HAND_SIDES_BY_CONTAINER
        self._slot_count = HAND_SIZE if self._is_hand else BACKPACK_SIZE
        self._rows = 1 if self._is_hand else 3
        self._columns = HAND_SIZE if self._is_hand else INVENTORY_COLUMNS
        self._inventory: dict = empty_inventory()
        self.selected_index: int | None = None
        self.source_index: int | None = None
        self._hover_index: int | None = None
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setMouseTracking(True)
        width = (
            INVENTORY_SLOT_MARGIN * 2
            + self._columns * INVENTORY_SLOT_SIZE
            + (self._columns - 1) * INVENTORY_SLOT_GAP
        )
        height = (
            INVENTORY_SLOT_MARGIN * 2
            + self._rows * INVENTORY_SLOT_SIZE
            + (self._rows - 1) * INVENTORY_SLOT_GAP
        )
        self.setFixedSize(width, height)
        self._name_font = QFont("Microsoft YaHei UI", 7)
        self._name_font.setPixelSize(INVENTORY_NAME_FONT_PIXELS)
        self._count_font = QFont("Microsoft YaHei UI", 8)
        self._count_font.setBold(True)
        self._count_font.setPixelSize(9)
        self._number_font = QFont("Segoe UI", 7)
        self._number_font.setPixelSize(8)
        self._update_accessibility()

    # -------------------------------------------------------------- state

    @property
    def inventory(self) -> dict:
        normalized = normalize_inventory(self._inventory)
        return normalized if normalized is not None else empty_inventory()

    @property
    def hand_side(self) -> str | None:
        return _HAND_SIDES_BY_CONTAINER.get(self.container)

    def set_inventory(self, inventory) -> None:
        normalized = normalize_inventory(inventory)
        self._inventory = normalized if normalized is not None else empty_inventory()
        self._update_accessibility()
        self.update()

    def set_selected_index(self, index: int | None) -> None:
        if index is not None and not 0 <= index < self._slot_count:
            index = None
        self.selected_index = index
        self._update_accessibility()
        self.update()

    def set_source_index(self, index: int | None) -> None:
        if index is not None and not 0 <= index < self._slot_count:
            index = None
        self.source_index = index
        self.update()

    def slot_rect(self, index: int) -> QRect:
        row, col = divmod(int(index), self._columns)
        x = INVENTORY_SLOT_MARGIN + col * (INVENTORY_SLOT_SIZE + INVENTORY_SLOT_GAP)
        y = INVENTORY_SLOT_MARGIN + row * (INVENTORY_SLOT_SIZE + INVENTORY_SLOT_GAP)
        return QRect(x, y, INVENTORY_SLOT_SIZE, INVENTORY_SLOT_SIZE)

    def slot_at(self, position) -> int | None:
        for index in range(self._slot_count):
            if self.slot_rect(index).contains(position):
                return index
        return None

    def _stack(self, index: int):
        slots = self._inventory.get(self.container)
        if not isinstance(slots, list) or not 0 <= index < len(slots):
            return None
        stack = slots[index]
        return stack if isinstance(stack, dict) else None

    def slot_key_hint(self, index: int) -> str:
        """Return the keyboard shortcut that selects one slot, if any."""
        side = self.hand_side
        if side == "right":
            return str(index + 1)
        if side == "left":
            return f"Ctrl+{index + 1}"
        return ""

    def slot_tooltip(self, index: int) -> str:
        label = _INVENTORY_CONTAINER_LABELS[self.container]
        key = self.slot_key_hint(index)
        key_note = f"，按 {key} 选择" if key else ""
        stack = self._stack(index)
        if stack is None:
            return f"{label}第 {index + 1} 格{key_note}：空"
        return (
            f"{item_name(stack.get('item'))} ×{stack.get('count', 0)}"
            f"（{label}第 {index + 1} 格{key_note}）"
        )

    def _update_accessibility(self) -> None:
        label = _INVENTORY_CONTAINER_LABELS[self.container]
        if self.container == "right_hand":
            name = "右手物品栏（数字键 1、2、3 选择当前格）"
        elif self.container == "left_hand":
            name = "左手物品栏（Ctrl+1、Ctrl+2、Ctrl+3 选择当前格）"
        else:
            name = "背包（27 格，Tab 或 I 开关）"
        if self.selected_index is not None:
            stack = self._stack(self.selected_index)
            content = (
                "空"
                if stack is None
                else f"{item_name(stack.get('item'))} ×{stack.get('count', 0)}"
            )
            name += f"，当前第 {self.selected_index + 1} 格：{content}"
        self.setAccessibleName(name)
        self.setAccessibleDescription(
            self.slot_tooltip(self.selected_index)
            if self.selected_index is not None
            else f"{label}共 {self._slot_count} 格"
        )

    # -------------------------------------------------------------- input

    def mousePressEvent(self, event) -> None:  # noqa: N802 - Qt API name
        if event.button() == Qt.MouseButton.LeftButton:
            index = self.slot_at(event.position().toPoint())
            if index is not None:
                event.accept()
                self.slotClicked.emit(self.container, index)
                return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event) -> None:  # noqa: N802 - Qt API name
        index = self.slot_at(event.position().toPoint())
        if index != self._hover_index:
            self._hover_index = index
            self.setToolTip("" if index is None else self.slot_tooltip(index))
            self.update()
        super().mouseMoveEvent(event)

    def leaveEvent(self, event) -> None:  # noqa: N802 - Qt API name
        self._hover_index = None
        self.setToolTip("")
        self.update()
        super().leaveEvent(event)

    # -------------------------------------------------------------- painting

    def paintEvent(self, event) -> None:  # noqa: N802 - Qt API name
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        if self.container == "left_hand":
            # Blue accents distinguish the off-hand from the green main hand.
            base_background, base_border = QColor("#111824"), QColor("#2f4056")
            hover_background, hover_border = QColor("#142030"), QColor("#3c5068")
            selected_background, selected_border = QColor("#182438"), QColor("#6ea8e8")
            number_color = QColor("#7189a8")
            number = lambda index: f"C{index + 1}"
        elif self.container == "right_hand":
            base_background, base_border = QColor("#111c15"), QColor("#2f4b39")
            hover_background, hover_border = QColor("#16241b"), QColor("#3c5444")
            selected_background, selected_border = QColor("#182a20"), QColor("#63c491")
            number_color = QColor("#6b957b")
            number = lambda index: str(index + 1)
        else:
            base_background, base_border = QColor("#111c15"), QColor("#2a3b30")
            hover_background, hover_border = QColor("#16241b"), QColor("#3c5444")
            selected_background, selected_border = QColor("#182a20"), QColor("#63c491")
            number_color = QColor("#5a6f60")
            number = lambda index: str(index + 1)
        for index in range(self._slot_count):
            rect = self.slot_rect(index)
            stack = self._stack(index)
            if index == self.source_index:
                background, border, width = QColor("#243328"), QColor("#f1c96a"), 2.0
            elif index == self.selected_index:
                background, border, width = selected_background, selected_border, 2.0
            elif index == self._hover_index:
                background, border, width = hover_background, hover_border, 1.0
            else:
                background, border, width = base_background, base_border, 1.0
            painter.setPen(QPen(border, width))
            painter.setBrush(background)
            painter.drawRoundedRect(QRectF(rect).adjusted(0.5, 0.5, -0.5, -0.5), 7, 7)
            painter.setFont(self._number_font)
            painter.setPen(number_color)
            painter.drawText(
                rect.adjusted(5, 2, -4, -4),
                Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop,
                number(index),
            )
            if stack is None:
                continue
            item = str(stack.get("item", ""))
            self._paint_item(painter, item, QRectF(rect))
            painter.setFont(self._count_font)
            painter.setPen(QColor("#f4fff8"))
            painter.drawText(
                rect.adjusted(2, 3, -4, 0),
                Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignTop,
                str(stack.get("count", 0)),
            )
            painter.setFont(self._name_font)
            painter.setPen(QColor("#cfe3d5"))
            painter.drawText(
                rect.adjusted(2, 0, -2, -3),
                Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignBottom,
                item_name(item),
            )
        painter.end()

    def _paint_item(self, painter: QPainter, item: str, slot: QRectF) -> None:
        center_x = slot.center().x()
        top = slot.top()
        if item == FLOWER_ITEM_ID:
            # Pale petals around a golden center on a green stem.
            painter.setPen(
                QPen(
                    QColor("#5f9c62"),
                    1.6,
                    Qt.PenStyle.SolidLine,
                    Qt.PenCapStyle.RoundCap,
                )
            )
            painter.drawLine(QPointF(center_x, top + 27), QPointF(center_x, top + 16))
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor("#5f9c62"))
            painter.drawEllipse(QPointF(center_x - 3.2, top + 22), 2.6, 1.3)
            painter.drawEllipse(QPointF(center_x + 3.2, top + 24), 2.4, 1.2)
            painter.setBrush(QColor("#f6f2dc"))
            for angle in range(0, 360, 72):
                radians = math.radians(angle)
                painter.drawEllipse(
                    QPointF(
                        center_x + math.cos(radians) * 4.1,
                        top + 15.5 + math.sin(radians) * 4.1,
                    ),
                    2.5,
                    2.5,
                )
            painter.setBrush(QColor("#f0c24f"))
            painter.drawEllipse(QPointF(center_x, top + 15.5), 2.1, 2.1)
        elif item == RASPBERRY_ITEM_ID:
            # A red cluster of drupelets under two green leaves.
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor("#4c8f5d"))
            painter.drawEllipse(QPointF(center_x - 3.5, top + 9.5), 3.6, 1.7)
            painter.drawEllipse(QPointF(center_x + 3.2, top + 9.5), 3.3, 1.6)
            for dx, dy in (
                (-3.6, 13.5),
                (3.6, 13.5),
                (-5.3, 17.5),
                (0.0, 17.5),
                (5.3, 17.5),
                (-2.6, 21.5),
                (2.6, 21.5),
                (0.0, 24.8),
            ):
                painter.setBrush(QColor("#c93d62"))
                painter.drawEllipse(QPointF(center_x + dx, top + dy), 2.4, 2.4)
                painter.setBrush(QColor("#f07a98"))
                painter.drawEllipse(QPointF(center_x + dx - 0.7, top + dy - 0.8), 0.9, 0.8)
        else:
            painter.setPen(QPen(QColor("#9fb0a3"), 1.0))
            painter.setBrush(QColor("#2b3b31"))
            painter.drawEllipse(QPointF(center_x, top + 18), 6, 6)


_BODY_NEED_FIELDS = (
    ("hydration", "水分"),
    ("nutrition", "饱食"),
    ("bodyTemperatureC", "体温 °C"),
    ("energy", "精力"),
    ("morale", "精神"),
)
_BODY_PHASE_LABELS = {
    "incubating": "潜伏期",
    "symptomatic": "症状期",
    "recovering": "恢复期",
}
#: Readable sleep quality bands (server value 0..1): good / fair / poor.
_SLEEP_QUALITY_GOOD = 0.75
_SLEEP_QUALITY_FAIR = 0.45


def _sleep_quality_label(value: object) -> str | None:
    """Map the visible ``sleepQuality`` number to 好 / 一般 / 差."""
    number = _finite_body_number(value)
    if number is None:
        return None
    if number >= _SLEEP_QUALITY_GOOD:
        return "好"
    if number >= _SLEEP_QUALITY_FAIR:
        return "一般"
    return "差"


def _sleep_progress_text(
    sleep_elapsed: object = None,
    sleep_can_wake: object = None,
) -> str:
    """Return the visible sleep-progress fragment for the status strip.

    A boolean server ``sleepCanWake`` is authoritative.  Legacy/partial
    watcher states without that field fall back to comparing the elapsed game
    hours against the server's minimum sleep duration.
    """
    if isinstance(sleep_can_wake, bool):
        can_wake = sleep_can_wake
    else:
        elapsed_value = _finite_body_number(sleep_elapsed)
        can_wake = (
            elapsed_value is not None
            and elapsed_value >= SLEEP_MIN_GAME_HOURS
        )
    if can_wake:
        return "已睡满，可按 Ctrl+R 醒来"
    elapsed_value = _finite_body_number(sleep_elapsed)
    if elapsed_value is None or elapsed_value < 0.0:
        elapsed_value = 0.0
    return (
        f"已睡 {elapsed_value:.1f}/{SLEEP_MIN_GAME_HOURS:.1f} 游戏小时"
    )


def _body_field(body: object, name: str, default=None):
    """Read one body field from a namespace or a plain mapping."""
    if body is None:
        return default
    if isinstance(body, dict):
        return body.get(name, default)
    return getattr(body, name, default)


def _finite_body_number(value: object) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    try:
        number = float(value)
    except (OverflowError, ValueError):
        return None
    return number if math.isfinite(number) else None


class BodyStatusPanel(QFrame):
    """Compact top-left body overlay.

    While collapsed it paints exactly one line: the current readable symptoms,
    the visible sleep state with quality and min-sleep progress
    (``睡眠中 · 质量 好 · 已睡 1.2/4.0 游戏小时`` or
    ``睡眠中 · 质量 好 · 已睡满，可按 Ctrl+R 醒来``), or the neutral
    ``状态尚可`` when there are none.  Expanding (H) adds the five public needs
    and active conditions.  The hidden health aggregate is never part of the
    public payload and is never drawn here.
    """

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("bodyPanel")
        self.setFrameShape(QFrame.Shape.NoFrame)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.expanded = False
        self._resting = False
        self._sleeping = False

        layout = QVBoxLayout(self)
        layout.setContentsMargins(9, 5, 9, 6)
        layout.setSpacing(2)

        header = QHBoxLayout()
        header.setContentsMargins(0, 0, 0, 0)
        header.setSpacing(6)
        self.title_label = QLabel("身体状态", self)
        self.title_label.setObjectName("bodyTitle")
        self.title_label.setTextFormat(Qt.TextFormat.PlainText)
        header.addWidget(self.title_label)
        header.addStretch(1)
        self.collapse_hint_label = QLabel("H 收起", self)
        self.collapse_hint_label.setObjectName("bodyHint")
        self.collapse_hint_label.setTextFormat(Qt.TextFormat.PlainText)
        header.addWidget(self.collapse_hint_label)
        layout.addLayout(header)

        strip = QHBoxLayout()
        strip.setContentsMargins(0, 0, 0, 0)
        strip.setSpacing(6)
        self.symptom_label = QLabel("状态尚可", self)
        self.symptom_label.setObjectName("bodySymptoms")
        self.symptom_label.setTextFormat(Qt.TextFormat.PlainText)
        self.symptom_label.setWordWrap(False)
        strip.addWidget(self.symptom_label)
        strip.addStretch(1)
        self.rest_label = QLabel("休息中", self)
        self.rest_label.setObjectName("bodyRest")
        self.rest_label.setTextFormat(Qt.TextFormat.PlainText)
        strip.addWidget(self.rest_label)
        layout.addLayout(strip)

        self.details_widget = QWidget(self)
        details_layout = QGridLayout(self.details_widget)
        details_layout.setContentsMargins(0, 2, 0, 0)
        details_layout.setHorizontalSpacing(5)
        details_layout.setVerticalSpacing(1)
        self._need_value_labels: dict[str, QLabel] = {}
        self._need_name_labels: dict[str, QLabel] = {}
        for position, (key, label) in enumerate(_BODY_NEED_FIELDS):
            row, column = divmod(position, 2)
            name_label = QLabel(label, self.details_widget)
            name_label.setObjectName("bodyNeedName")
            name_label.setTextFormat(Qt.TextFormat.PlainText)
            value_label = QLabel("—", self.details_widget)
            value_label.setObjectName("bodyNeedValue")
            value_label.setTextFormat(Qt.TextFormat.PlainText)
            value_label.setAlignment(
                Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter
            )
            value_label.setMinimumWidth(34)
            details_layout.addWidget(name_label, row, column * 2)
            details_layout.addWidget(value_label, row, column * 2 + 1)
            self._need_name_labels[key] = name_label
            self._need_value_labels[key] = value_label
        self.condition_label = QLabel("疾病：无", self.details_widget)
        self.condition_label.setObjectName("bodyCondition")
        self.condition_label.setTextFormat(Qt.TextFormat.PlainText)
        self.condition_label.setWordWrap(True)
        details_layout.addWidget(self.condition_label, 3, 0, 1, 4)
        layout.addWidget(self.details_widget)

        self.set_expanded(False)
        self.set_body(None, False)

    def set_body(
        self,
        body: object | None,
        resting: bool = False,
        sleeping: bool = False,
        sleep_quality: object = None,
        sleep_elapsed: object = None,
        sleep_can_wake: object = None,
    ) -> None:
        raw_needs = _body_field(body, "needs", None)
        if not isinstance(raw_needs, dict):
            raw_needs = {}
        for key, label in _BODY_NEED_FIELDS:
            number = _finite_body_number(raw_needs.get(key))
            text = "—" if number is None else f"{number:.1f}"
            value_label = self._need_value_labels[key]
            value_label.setText(text)
            value_label.setAccessibleName(f"{label} {text}")
        raw_symptoms = _body_field(body, "symptoms", ())
        symptoms: list[str] = []
        if isinstance(raw_symptoms, (list, tuple)):
            for symptom in raw_symptoms:
                if (
                    isinstance(symptom, str)
                    and symptom.strip() != ""
                    and symptom.strip() not in symptoms
                ):
                    symptoms.append(symptom.strip())
        symptom_list = "、".join(symptoms)
        if sleeping:
            quality_label = _sleep_quality_label(sleep_quality)
            sleep_parts = ["睡眠中"]
            if quality_label is not None:
                sleep_parts.append(f"质量 {quality_label}")
            sleep_parts.append(
                _sleep_progress_text(sleep_elapsed, sleep_can_wake)
            )
            sleep_text = " · ".join(sleep_parts)
            if symptoms:
                symptom_text = sleep_text + " · 症状：" + symptom_list
                symptom_accessible = (
                    "身体状态：" + sleep_text + "；身体症状：" + symptom_list
                )
            else:
                symptom_text = sleep_text
                symptom_accessible = "身体状态：" + sleep_text
        elif symptoms:
            symptom_text = "症状：" + symptom_list
            symptom_accessible = "身体症状：" + symptom_list
        else:
            symptom_text = "状态尚可"
            symptom_accessible = "身体症状：无"
        self.symptom_label.setText(symptom_text)
        self.symptom_label.setToolTip(symptom_text)
        self.symptom_label.setAccessibleName(symptom_accessible)
        raw_conditions = _body_field(body, "conditions", ())
        conditions: list[str] = []
        if isinstance(raw_conditions, (list, tuple)):
            for condition in raw_conditions:
                new_key = _body_field(condition, "key", "")
                name = _body_field(condition, "name", "")
                phase = _body_field(condition, "phase", "")
                if not isinstance(name, str) or name == "":
                    name = new_key if isinstance(new_key, str) else ""
                if not isinstance(name, str) or name == "":
                    continue
                text = name
                if isinstance(phase, str) and phase:
                    text += " · " + _BODY_PHASE_LABELS.get(phase, phase)
                conditions.append(text)
        condition_text = "疾病：" + "；".join(conditions) if conditions else "疾病：无"
        self.condition_label.setText(condition_text)
        self.condition_label.setAccessibleName(condition_text)
        self._resting = bool(resting)
        self._sleeping = bool(sleeping)
        self.rest_label.setVisible(self._resting)
        self.adjustSize()

    def set_expanded(self, expanded: bool) -> None:
        expanded = bool(expanded)
        self.expanded = expanded
        self.title_label.setVisible(expanded)
        self.collapse_hint_label.setVisible(expanded)
        self.details_widget.setVisible(expanded)
        self.adjustSize()

    def is_expanded(self) -> bool:
        return self.expanded


_MAP_TERRAIN_LABELS = {
    "grass": "草地",
    "river": "河流",
    "wetland": "湿地",
    "stream": "小溪",
    "great_river": "江",
    "ocean": "海洋",
    "tundra": "苔原",
    "snow": "雪地",
    "riverbank": "河滩",
}
_MAP_LEGEND_MARKERS = (
    ("self", "玩家（你）"),
    ("actor_human", "其他玩家"),
    ("actor_ai", "AI 角色"),
    ("tree", "树"),
    ("bush_mature", "树莓丛（成熟）"),
    ("bush_immature", "树莓丛（未成熟）"),
    ("rock", "岩石"),
    ("stump", "树桩"),
    ("rabbit", "兔"),
    ("bird", "鸟"),
    ("fox", "狐"),
    ("structure_wall", "残墙"),
    ("structure_pillar", "石柱"),
    ("structure_floor", "石板"),
    ("structure_rubble", "碎石"),
    ("unknown", "未知目标"),
)


def _paint_map_marker(
    painter: QPainter,
    cx: float,
    cy: float,
    marker: str,
    size: float,
    *,
    mature: bool = True,
) -> None:
    """Paint one compact map symbol (shared by the map and its legend)."""
    r = max(3.0, float(size) / 2.0)
    painter.save()
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    outline = QPen(
        QColor(8, 14, 11, 215),
        max(1.0, size * 0.08),
        Qt.PenStyle.SolidLine,
        Qt.PenCapStyle.RoundCap,
        Qt.PenJoinStyle.RoundJoin,
    )
    if marker == "self":
        painter.setPen(QPen(QColor(255, 221, 146, 245), max(1.5, size * 0.17)))
        painter.setBrush(QColor(18, 30, 40, 230))
        painter.drawEllipse(QPointF(cx, cy), r, r)
        painter.setPen(QPen(QColor("#e3f0ff"), max(0.9, size * 0.07)))
        painter.setBrush(QColor("#5d86c4"))
        painter.drawEllipse(QPointF(cx, cy), r * 0.66, r * 0.66)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor("#f4d4ae"))
        painter.drawEllipse(QPointF(cx, cy - r * 0.12), r * 0.27, r * 0.30)
    elif marker == "actor_human":
        painter.setPen(outline)
        painter.setBrush(QColor("#5d86c4"))
        painter.drawEllipse(QPointF(cx, cy), r * 0.86, r * 0.86)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor("#f4d4ae"))
        painter.drawEllipse(QPointF(cx, cy - r * 0.18), r * 0.36, r * 0.38)
        painter.setBrush(QColor("#2c456d"))
        painter.drawEllipse(QPointF(cx, cy + r * 0.42), r * 0.52, r * 0.30)
    elif marker == "actor_ai":
        diamond = QPainterPath()
        diamond.moveTo(cx, cy - r * 1.06)
        diamond.lineTo(cx + r * 0.92, cy)
        diamond.lineTo(cx, cy + r * 1.06)
        diamond.lineTo(cx - r * 0.92, cy)
        diamond.closeSubpath()
        painter.setPen(QPen(QColor("#8f622c"), max(1.0, size * 0.10)))
        painter.setBrush(QColor("#ffe29a"))
        painter.drawPath(diamond)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor("#4a3520"))
        painter.drawEllipse(QPointF(cx - r * 0.26, cy - r * 0.04), r * 0.11, r * 0.15)
        painter.drawEllipse(QPointF(cx + r * 0.26, cy - r * 0.04), r * 0.11, r * 0.15)
    elif marker == "tree":
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor("#4a3421"))
        painter.drawRect(QRectF(cx - r * 0.16, cy + r * 0.05, r * 0.32, r * 0.85))
        painter.setPen(QPen(QColor(8, 24, 15, 220), max(0.9, size * 0.07)))
        painter.setBrush(QColor("#3f7f4f"))
        painter.drawEllipse(QPointF(cx - r * 0.28, cy - r * 0.10), r * 0.62, r * 0.62)
        painter.drawEllipse(QPointF(cx + r * 0.30, cy - r * 0.05), r * 0.56, r * 0.56)
        painter.setBrush(QColor("#5da36b"))
        painter.drawEllipse(QPointF(cx, cy - r * 0.45), r * 0.66, r * 0.64)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(198, 230, 165, 120))
        painter.drawEllipse(QPointF(cx - r * 0.18, cy - r * 0.65), r * 0.20, r * 0.14)
    elif marker in ("bush_mature", "bush_immature"):
        is_mature = marker == "bush_mature"
        painter.setPen(QPen(QColor(8, 24, 15, 210), max(0.9, size * 0.07)))
        painter.setBrush(QColor("#4f8c55") if is_mature else QColor("#73816a"))
        for dx, dy, radius in ((-0.42, 0.16, 0.52), (0.42, 0.16, 0.52), (0.0, -0.22, 0.66)):
            painter.drawEllipse(QPointF(cx + dx * r, cy + dy * r), radius * r, radius * r)
        painter.setPen(Qt.PenStyle.NoPen)
        if is_mature:
            painter.setBrush(QColor("#d94a5a"))
            for dx, dy in ((-0.38, 0.05), (0.22, -0.28), (0.40, 0.28), (0.0, 0.30)):
                painter.drawEllipse(QPointF(cx + dx * r, cy + dy * r), r * 0.17, r * 0.17)
            painter.setBrush(QColor("#f07a98"))
            for dx, dy in ((-0.41, 0.01), (0.19, -0.32)):
                painter.drawEllipse(QPointF(cx + dx * r, cy + dy * r), r * 0.07, r * 0.07)
        else:
            painter.setBrush(QColor(201, 205, 175, 180))
            for dx, dy in ((-0.38, 0.05), (0.22, -0.28), (0.40, 0.28)):
                painter.drawEllipse(QPointF(cx + dx * r, cy + dy * r), r * 0.09, r * 0.09)
    elif marker == "rock":
        painter.setPen(
            QPen(
                QColor(10, 16, 14, 225),
                max(1.0, size * 0.08),
                Qt.PenStyle.SolidLine,
                Qt.PenCapStyle.RoundCap,
                Qt.PenJoinStyle.RoundJoin,
            )
        )
        painter.setBrush(QColor("#939c97"))
        rock = QPainterPath()
        rock.moveTo(cx - r * 0.88, cy + r * 0.62)
        rock.lineTo(cx - r * 0.98, cy + r * 0.10)
        rock.lineTo(cx - r * 0.48, cy - r * 0.56)
        rock.lineTo(cx + r * 0.08, cy - r * 0.82)
        rock.lineTo(cx + r * 0.72, cy - r * 0.45)
        rock.lineTo(cx + r * 0.98, cy + r * 0.12)
        rock.lineTo(cx + r * 0.72, cy + r * 0.66)
        rock.lineTo(cx - r * 0.28, cy + r * 0.78)
        rock.closeSubpath()
        painter.drawPath(rock)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor("#c3ccc5"))
        facet = QPainterPath()
        facet.moveTo(cx - r * 0.58, cy - r * 0.02)
        facet.lineTo(cx - r * 0.20, cy - r * 0.50)
        facet.lineTo(cx + r * 0.25, cy - r * 0.55)
        facet.lineTo(cx + r * 0.10, cy - r * 0.08)
        facet.lineTo(cx - r * 0.34, cy + r * 0.22)
        facet.closeSubpath()
        painter.drawPath(facet)
        painter.setBrush(QColor("#6f7975"))
        painter.drawEllipse(QPointF(cx + r * 0.46, cy + r * 0.35), r * 0.18, r * 0.27)
        painter.setPen(
            QPen(
                QColor("#4f5956"),
                max(0.8, size * 0.05),
                Qt.PenStyle.SolidLine,
                Qt.PenCapStyle.RoundCap,
            )
        )
        painter.drawLine(
            QPointF(cx - r * 0.10, cy + r * 0.05),
            QPointF(cx + r * 0.12, cy + r * 0.55),
        )
    elif marker == "stump":
        trunk = QPainterPath()
        trunk.moveTo(cx - r * 0.80, cy + r * 0.78)
        trunk.lineTo(cx - r * 0.66, cy - r * 0.18)
        trunk.lineTo(cx + r * 0.66, cy - r * 0.18)
        trunk.lineTo(cx + r * 0.80, cy + r * 0.78)
        trunk.quadTo(cx, cy + r * 1.06, cx - r * 0.80, cy + r * 0.78)
        trunk.closeSubpath()
        painter.setPen(
            QPen(
                QColor(42, 25, 12, 230),
                max(1.0, size * 0.09),
                Qt.PenStyle.SolidLine,
                Qt.PenCapStyle.RoundCap,
                Qt.PenJoinStyle.RoundJoin,
            )
        )
        painter.setBrush(QColor("#8a603b"))
        painter.drawPath(trunk)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor("#6b4a2f"))
        painter.drawEllipse(QPointF(cx - r * 0.46, cy + r * 0.72), r * 0.28, r * 0.14)
        painter.drawEllipse(QPointF(cx + r * 0.44, cy + r * 0.76), r * 0.26, r * 0.13)
        painter.setBrush(QColor("#d5ab73"))
        painter.drawEllipse(QPointF(cx, cy - r * 0.18), r * 0.68, r * 0.30)
        painter.setPen(QPen(QColor("#8a603b"), max(0.8, size * 0.055)))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawEllipse(QPointF(cx, cy - r * 0.18), r * 0.40, r * 0.17)
        painter.setPen(QPen(QColor("#6b4a2f"), max(0.7, size * 0.045)))
        painter.drawEllipse(QPointF(cx, cy - r * 0.18), r * 0.16, r * 0.07)
    elif marker == "rabbit":
        rabbit_outline = QPen(QColor("#5a4630"), max(0.9, size * 0.07))
        painter.setPen(rabbit_outline)
        painter.setBrush(QColor("#f1e7cf"))
        painter.drawEllipse(QPointF(cx - r * 0.30, cy - r * 0.74), r * 0.20, r * 0.48)
        painter.drawEllipse(QPointF(cx + r * 0.30, cy - r * 0.74), r * 0.20, r * 0.48)
        painter.setBrush(QColor("#fff7e6"))
        painter.drawEllipse(QPointF(cx, cy + r * 0.16), r * 0.78, r * 0.66)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor("#d99b9b"))
        painter.drawEllipse(QPointF(cx - r * 0.30, cy - r * 0.68), r * 0.08, r * 0.28)
        painter.drawEllipse(QPointF(cx + r * 0.30, cy - r * 0.68), r * 0.08, r * 0.28)
        painter.setBrush(QColor("#2c2a25"))
        painter.drawEllipse(QPointF(cx - r * 0.28, cy + r * 0.02), r * 0.10, r * 0.11)
        painter.drawEllipse(QPointF(cx + r * 0.28, cy + r * 0.02), r * 0.10, r * 0.11)
        painter.setBrush(QColor("#d98d8d"))
        painter.drawEllipse(QPointF(cx, cy + r * 0.22), r * 0.10, r * 0.08)
    elif marker == "bird":
        for direction in (-1.0, 1.0):
            wing = QPainterPath()
            wing.moveTo(cx, cy + r * 0.18)
            wing.cubicTo(
                cx + direction * r * 0.32,
                cy - r * 0.70,
                cx + direction * r * 0.92,
                cy - r * 0.78,
                cx + direction * r * 1.06,
                cy - r * 0.18,
            )
            wing.cubicTo(
                cx + direction * r * 0.74,
                cy - r * 0.08,
                cx + direction * r * 0.34,
                cy + r * 0.10,
                cx,
                cy + r * 0.30,
            )
            wing.closeSubpath()
            painter.setPen(QPen(QColor("#244859"), max(0.8, size * 0.06)))
            painter.setBrush(QColor("#bde3f2"))
            painter.drawPath(wing)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor("#31596b"))
        painter.drawEllipse(QPointF(cx, cy + r * 0.16), r * 0.20, r * 0.28)
        painter.setBrush(QColor("#eab65e"))
        beak = QPainterPath()
        beak.moveTo(cx, cy + r * 0.10)
        beak.lineTo(cx + r * 0.26, cy + r * 0.26)
        beak.lineTo(cx, cy + r * 0.40)
        beak.closeSubpath()
        painter.drawPath(beak)
    elif marker == "fox":
        head = QPainterPath()
        head.moveTo(cx - r * 0.95, cy + r * 0.55)
        head.lineTo(cx - r * 0.72, cy - r * 0.72)
        head.lineTo(cx - r * 0.30, cy - r * 0.18)
        head.lineTo(cx, cy - r * 0.42)
        head.lineTo(cx + r * 0.30, cy - r * 0.18)
        head.lineTo(cx + r * 0.72, cy - r * 0.72)
        head.lineTo(cx + r * 0.95, cy + r * 0.55)
        head.closeSubpath()
        painter.setPen(QPen(QColor("#4f2b16"), max(1.0, size * 0.09)))
        painter.setBrush(QColor("#df7f3e"))
        painter.drawPath(head)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor("#f8e6cf"))
        painter.drawEllipse(QPointF(cx, cy + r * 0.38), r * 0.42, r * 0.30)
        painter.setBrush(QColor("#271b12"))
        painter.drawEllipse(QPointF(cx - r * 0.34, cy - r * 0.02), r * 0.10, r * 0.12)
        painter.drawEllipse(QPointF(cx + r * 0.34, cy - r * 0.02), r * 0.10, r * 0.12)
        painter.drawEllipse(QPointF(cx, cy + r * 0.44), r * 0.12, r * 0.09)
    elif marker == "structure_wall":
        # A squat, seamed masonry block: blocking stone, not a tree/rock icon.
        painter.setPen(
            QPen(
                QColor(34, 30, 23, 235),
                max(0.9, size * 0.085),
                Qt.PenStyle.SolidLine,
                Qt.PenCapStyle.RoundCap,
                Qt.PenJoinStyle.RoundJoin,
            )
        )
        painter.setBrush(QColor("#b3a88c"))
        painter.drawRoundedRect(
            QRectF(cx - r * 0.88, cy - r * 0.76, r * 1.76, r * 1.52),
            r * 0.14,
            r * 0.14,
        )
        painter.setPen(QPen(QColor(62, 53, 39, 185), max(0.7, size * 0.052)))
        painter.drawLine(
            QPointF(cx - r * 0.76, cy - r * 0.02), QPointF(cx + r * 0.76, cy - r * 0.02)
        )
        painter.drawLine(
            QPointF(cx - r * 0.14, cy - r * 0.68), QPointF(cx - r * 0.14, cy - r * 0.06)
        )
        painter.drawLine(
            QPointF(cx + r * 0.32, cy + r * 0.04), QPointF(cx + r * 0.32, cy + r * 0.64)
        )
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(236, 224, 192, 95))
        painter.drawRect(QRectF(cx - r * 0.64, cy - r * 0.62, r * 0.48, r * 0.15))
    elif marker == "structure_pillar":
        # A column seen from above: drum, inner ring and lit boss.
        painter.setPen(
            QPen(
                QColor(34, 30, 23, 235),
                max(0.9, size * 0.085),
                Qt.PenStyle.SolidLine,
                Qt.PenCapStyle.RoundCap,
                Qt.PenJoinStyle.RoundJoin,
            )
        )
        painter.setBrush(QColor("#b9ae92"))
        painter.drawEllipse(QPointF(cx, cy), r * 0.84, r * 0.84)
        painter.setPen(QPen(QColor(66, 57, 42, 215), max(0.8, size * 0.06)))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawEllipse(QPointF(cx, cy), r * 0.52, r * 0.52)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor("#d4c7a6"))
        painter.drawEllipse(QPointF(cx - r * 0.10, cy - r * 0.12), r * 0.25, r * 0.25)
        painter.setBrush(QColor(72, 62, 46, 145))
        painter.drawEllipse(QPointF(cx + r * 0.30, cy + r * 0.31), r * 0.14, r * 0.14)
    elif marker == "structure_floor":
        # Low walkable flagstone: deliberately faint and only a slab outline.
        painter.setPen(QPen(QColor(216, 201, 159, 120), max(0.8, size * 0.052)))
        painter.setBrush(QColor(152, 141, 112, 95))
        painter.drawRoundedRect(
            QRectF(cx - r * 0.62, cy - r * 0.60, r * 1.24, r * 1.20),
            r * 0.10,
            r * 0.10,
        )
        painter.setPen(QPen(QColor(62, 53, 39, 135), max(0.7, size * 0.045)))
        painter.drawLine(
            QPointF(cx - r * 0.48, cy + r * 0.10), QPointF(cx + r * 0.40, cy - r * 0.38)
        )
    elif marker == "structure_rubble":
        # Walkable stone chips: three tiny muted pebbles with soft shadows.
        painter.setPen(Qt.PenStyle.NoPen)
        for dx, dy, radius in (
            (-0.40, 0.20, 0.25),
            (0.26, -0.22, 0.30),
            (0.38, 0.36, 0.20),
        ):
            painter.setBrush(QColor(36, 31, 23, 115))
            painter.drawEllipse(
                QPointF(cx + (dx + 0.06) * r, cy + (dy + 0.12) * r),
                radius * r * 1.05,
                radius * r * 0.88,
            )
            painter.setBrush(QColor("#aa9f85"))
            painter.drawEllipse(
                QPointF(cx + dx * r, cy + dy * r), radius * r, radius * r * 0.84
            )
    else:
        painter.setPen(outline)
        painter.setBrush(QColor("#8b968e"))
        painter.drawEllipse(QPointF(cx, cy), r * 0.86, r * 0.86)
        font = QFont("Segoe UI")
        font.setBold(True)
        font.setPixelSize(max(8, int(size * 0.95)))
        painter.setFont(font)
        painter.setPen(QColor("#101713"))
        painter.drawText(
            QRectF(cx - r, cy - r, 2.0 * r, 2.0 * r),
            Qt.AlignmentFlag.AlignCenter,
            "?",
        )
    painter.restore()


class MapCanvas(QWidget):
    """Graphical rendering of one map snapshot (no game-state mutation)."""

    def __init__(
        self,
        tile_pixmaps: dict[int, QPixmap],
        appearances,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._tile_pixmaps = tile_pixmaps or {}
        self._appearances = appearances or {}
        self._state: dict | None = None
        self._message = "正在获取地图…"
        self._cache_image: QImage | None = None
        self._cache_key: tuple | None = None
        self._solar_clock = _SolarUiClock()
        self._solar_source: SolarSnapshot | None = None
        self.setMinimumSize(640, 380)
        self.setAttribute(Qt.WidgetAttribute.WA_OpaquePaintEvent, True)

    def set_state(self, state: dict) -> None:
        self._state = state
        self._message = ""
        self._cache_image = None
        self._cache_key = None
        self._solar_source = (
            SolarSnapshot.from_payload(state.get("solar"))
            if isinstance(state, dict)
            else None
        )
        self.update()

    def set_message(self, message: str) -> None:
        self._message = message
        self.update()

    def _build_terrain_cache(self, view: dict, cell: float) -> QImage:
        width = int(view["width"])
        height = int(view["height"])
        pixel_width = max(1, int(math.ceil(width * cell)))
        pixel_height = max(1, int(math.ceil(height * cell)))
        tile_width = width * cell
        tile_height = height * cell
        image = QImage(pixel_width, pixel_height, QImage.Format.Format_ARGB32_Premultiplied)
        image.fill(QColor("#07100b"))
        painter = QPainter(image)
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
        tiles = view["tiles"]
        for row in range(height):
            for col in range(width):
                try:
                    code = int(tiles[row][col])
                except (TypeError, ValueError, IndexError):
                    code = 0
                target = QRectF(
                    (col / width) * tile_width,
                    (row / height) * tile_height,
                    tile_width / width,
                    tile_height / height,
                )
                pixmap = self._tile_pixmaps.get(code)
                if pixmap is not None and not pixmap.isNull():
                    painter.drawPixmap(
                        target,
                        pixmap,
                        QRectF(0.0, 0.0, pixmap.width(), pixmap.height()),
                    )
                    continue
                terrain_id = code // VARIANTS_PER_TERRAIN
                variant = code % VARIANTS_PER_TERRAIN
                appearance = self._appearances.get(terrain_id)
                if appearance is not None and appearance.palette:
                    painter.fillRect(
                        target,
                        QColor(appearance.palette[variant % len(appearance.palette)][0]),
                    )
                else:
                    painter.fillRect(target, QColor("#223226"))
        painter.end()
        return image

    def paintEvent(self, event) -> None:  # noqa: N802 - Qt API name
        painter = QPainter(self)
        painter.fillRect(self.rect(), QColor("#07100b"))
        state = self._state
        view = state.get("view") if isinstance(state, dict) else None
        if not isinstance(view, dict):
            painter.setPen(QColor("#a9c2b0"))
            painter.setFont(QFont("Microsoft YaHei UI", 12))
            painter.drawText(self.rect(), Qt.AlignmentFlag.AlignCenter, self._message)
            painter.end()
            return
        try:
            width = int(view["width"])
            height = int(view["height"])
            origin_x = int(view["x0"])
            origin_y = int(view["y0"])
            tiles = view["tiles"]
            if (
                width < 1
                or height < 1
                or not isinstance(tiles, list)
                or len(tiles) != height
                or any(not isinstance(row, list) or len(row) != width for row in tiles)
            ):
                raise ValueError("bad map dimensions")
        except (KeyError, TypeError, ValueError):
            painter.setPen(QColor("#ffb38a"))
            painter.setFont(QFont("Microsoft YaHei UI", 11))
            painter.drawText(
                self.rect(),
                Qt.AlignmentFlag.AlignCenter,
                "地图数据格式无效",
            )
            painter.end()
            return
        available = QRectF(self.rect()).adjusted(10.0, 10.0, -10.0, -10.0)
        cell = min(available.width() / width, available.height() / height)
        if cell <= 0.0:
            painter.end()
            return
        map_width = width * cell
        map_height = height * cell
        map_rect = QRectF(
            available.left() + (available.width() - map_width) / 2.0,
            available.top() + (available.height() - map_height) / 2.0,
            map_width,
            map_height,
        )
        cache_key = (id(state), width, height, round(cell, 5))
        if self._cache_image is None or self._cache_key != cache_key:
            self._cache_image = self._build_terrain_cache(view, cell)
            self._cache_key = cache_key
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
        painter.drawImage(map_rect, self._cache_image)
        # Per-column night tint over the terrain, below markers and labels.
        solar = self._solar_clock.now(self._solar_source)
        gradient = solar_tint_gradient(
            solar,
            origin_x,
            origin_x + width,
            map_rect.left(),
            map_rect.right(),
        )
        if gradient is not None:
            painter.save()
            painter.setClipRect(map_rect)
            painter.fillRect(map_rect, QBrush(gradient))
            painter.restore()
        painter.setPen(QPen(QColor(170, 220, 190, 90), 1.0))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawRect(map_rect)

        def point_for(x: int, y: int) -> QPointF | None:
            col = x - origin_x
            row = y - origin_y
            if not (0 <= col < width and 0 <= row < height):
                return None
            return QPointF(
                map_rect.left() + (col + 0.5) * cell,
                map_rect.top() + (row + 0.5) * cell,
            )

        marker_size = max(10.0, min(19.0, cell * 2.2))
        markers: list[tuple[int, str, int, int, str, bool]] = []
        for index, entity in enumerate(state.get("entities", ()) or ()):
            kind = str(getattr(entity, "kind", "") if not isinstance(entity, dict) else entity.get("kind", ""))
            identity = str(
                getattr(entity, "entity_id", None)
                if not isinstance(entity, dict)
                else entity.get("id", "")
            ) or f"entity-{index}"
            if kind == "tree":
                marker = "tree"
                layer = 2
            elif kind == "raspberry_bush":
                mature = bool(
                    getattr(entity, "mature", True)
                    if not isinstance(entity, dict)
                    else entity.get("mature", True)
                )
                marker = "bush_mature" if mature else "bush_immature"
                layer = 1
            elif kind == "rock":
                marker = "rock"
                layer = 0
            elif kind == "stump":
                marker = "stump"
                layer = 0
            else:
                marker = "unknown"
                layer = 0
            markers.append(
                (
                    layer,
                    marker,
                    int(getattr(entity, "x", 0) if not isinstance(entity, dict) else entity.get("x", 0)),
                    int(getattr(entity, "y", 0) if not isinstance(entity, dict) else entity.get("y", 0)),
                    identity,
                    True,
                )
            )
        raw_structures = state.get("structures")
        if isinstance(raw_structures, (list, tuple)):
            for index, block in enumerate(raw_structures):
                if isinstance(block, dict):
                    kind = str(block.get("kind", ""))
                    raw_x, raw_y = block.get("x"), block.get("y")
                else:
                    kind = str(getattr(block, "kind", ""))
                    raw_x = getattr(block, "x", None)
                    raw_y = getattr(block, "y", None)
                marker = _STRUCTURE_MAP_MARKERS.get(kind)
                if marker is None or isinstance(raw_x, bool) or isinstance(raw_y, bool):
                    continue
                try:
                    block_x, block_y = int(raw_x), int(raw_y)
                except (TypeError, ValueError):
                    continue
                # Structure blocks sit below all existing scenery/creature/
                # actor/self markers, so their priority semantics are unchanged.
                layer = -1 if kind in (WALL_KIND, PILLAR_KIND) else -2
                markers.append(
                    (layer, marker, block_x, block_y, f"structure-{index}", False)
                )
        for index, creature in enumerate(state.get("creatures", ()) or ()):
            kind = str(getattr(creature, "kind", "") if not isinstance(creature, dict) else creature.get("kind", ""))
            identity = str(
                getattr(creature, "creature_id", None)
                if not isinstance(creature, dict)
                else creature.get("id", "")
            ) or f"creature-{index}"
            marker = kind if kind in ("rabbit", "bird", "fox") else "unknown"
            markers.append(
                (
                    3,
                    marker,
                    int(getattr(creature, "x", 0) if not isinstance(creature, dict) else creature.get("x", 0)),
                    int(getattr(creature, "y", 0) if not isinstance(creature, dict) else creature.get("y", 0)),
                    identity,
                    True,
                )
            )
        self_actor = state.get("self") if isinstance(state.get("self"), dict) else {}
        self_id = str(state.get("selfActorId") or self_actor.get("actorId") or "")
        for index, actor in enumerate(state.get("actors", ()) or ()):
            actor_id = str(
                getattr(actor, "actor_id", None)
                if not isinstance(actor, dict)
                else actor.get("actorId", "")
            )
            if actor_id == self_id:
                continue
            kind = str(getattr(actor, "kind", "") if not isinstance(actor, dict) else actor.get("kind", ""))
            marker = (
                "actor_human"
                if kind == "human"
                else "actor_ai"
                if kind == "ai"
                else "unknown"
            )
            markers.append(
                (
                    4,
                    marker,
                    int(getattr(actor, "x", 0) if not isinstance(actor, dict) else actor.get("x", 0)),
                    int(getattr(actor, "y", 0) if not isinstance(actor, dict) else actor.get("y", 0)),
                    actor_id or f"actor-{index}",
                    False,
                )
            )
        try:
            self_x = int(self_actor.get("x"))
            self_y = int(self_actor.get("y"))
        except (TypeError, ValueError):
            self_x = self_y = None
        if self_x is not None and self_y is not None:
            markers.append((5, "self", self_x, self_y, self_id or "self", False))
        # Structure blocks sit below structure entities (rock/stump), which
        # sit below bushes, which sit below trees; creatures, actors and the
        # player draw on top of all scenery.
        for order, marker, x, y, identity, jitter in sorted(
            markers,
            key=lambda item: (item[0], item[3], item[2], item[4]),
        ):
            point = point_for(x, y)
            if point is None:
                continue
            if jitter:
                phase = _stable_phase(identity)
                point = QPointF(
                    point.x() + math.cos(phase) * cell * 0.16,
                    point.y() + math.sin(phase) * cell * 0.16,
                )
            size = marker_size
            if marker in ("structure_wall", "structure_pillar"):
                size = marker_size * 0.78
            elif marker in ("structure_floor", "structure_rubble"):
                size = marker_size * 0.55
            _paint_map_marker(
                painter,
                point.x(),
                point.y(),
                marker,
                size,
                mature=marker != "bush_immature",
            )
        painter.end()


class _MapLegendSwatch(QWidget):
    def __init__(
        self,
        *,
        pixmap: QPixmap | None = None,
        appearance=None,
        marker: str | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._pixmap = pixmap
        self._appearance = appearance
        self._marker = marker
        self.setFixedSize(22, 18)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)

    def paintEvent(self, event) -> None:  # noqa: N802 - Qt API name
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        if self._marker is not None:
            _paint_map_marker(painter, 11.0, 9.0, self._marker, 14.0)
        elif self._pixmap is not None and not self._pixmap.isNull():
            painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
            painter.drawPixmap(
                QRectF(1.0, 1.0, 20.0, 16.0),
                self._pixmap,
                QRectF(0.0, 0.0, self._pixmap.width(), self._pixmap.height()),
            )
            painter.setPen(QPen(QColor(205, 230, 215, 110), 1.0))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawRect(QRectF(1.0, 1.0, 20.0, 16.0))
        elif self._appearance is not None and self._appearance.palette:
            top_color, bottom_color = self._appearance.palette[0]
            gradient = QLinearGradient(0.0, 1.0, 0.0, 17.0)
            gradient.setColorAt(0.0, QColor(top_color))
            gradient.setColorAt(1.0, QColor(bottom_color))
            painter.setPen(QPen(QColor(205, 230, 215, 110), 1.0))
            painter.setBrush(QBrush(gradient))
            painter.drawRoundedRect(QRectF(1.0, 1.0, 20.0, 16.0), 3.0, 3.0)
        painter.end()


class MapLegendWidget(QFrame):
    """Readable legend for terrain styles and every map symbol."""

    def __init__(
        self,
        appearances,
        tile_pixmaps: dict[int, QPixmap] | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setObjectName("mapLegend")
        self.setFrameShape(QFrame.Shape.NoFrame)
        self.entries: list[str] = []
        tile_pixmaps = tile_pixmaps or {}
        layout = QVBoxLayout(self)
        layout.setContentsMargins(10, 6, 10, 8)
        layout.setSpacing(4)
        title = QLabel("图例", self)
        title.setObjectName("mapLegendTitle")
        title.setTextFormat(Qt.TextFormat.PlainText)
        layout.addWidget(title)
        grid = QGridLayout()
        grid.setContentsMargins(0, 0, 0, 0)
        grid.setHorizontalSpacing(14)
        grid.setVerticalSpacing(3)
        column_count = 4
        index = 0

        def add_item(label: str, *, pixmap=None, appearance=None, marker=None) -> None:
            nonlocal index
            item = QWidget(self)
            row_layout = QHBoxLayout(item)
            row_layout.setContentsMargins(0, 0, 0, 0)
            row_layout.setSpacing(4)
            row_layout.addWidget(
                _MapLegendSwatch(
                    pixmap=pixmap,
                    appearance=appearance,
                    marker=marker,
                    parent=item,
                )
            )
            text = QLabel(label, item)
            text.setObjectName("mapLegendLabel")
            text.setTextFormat(Qt.TextFormat.PlainText)
            row_layout.addWidget(text)
            grid.addWidget(item, index // column_count, index % column_count)
            self.entries.append(label)
            index += 1

        for terrain_id, appearance in appearances.items():
            code = terrain_id * VARIANTS_PER_TERRAIN
            label = _MAP_TERRAIN_LABELS.get(appearance.style, appearance.style)
            add_item(
                label,
                pixmap=tile_pixmaps.get(code),
                appearance=appearance,
            )
        for marker, label in _MAP_LEGEND_MARKERS:
            add_item(label, marker=marker)
        layout.addLayout(grid)
        self.setAccessibleName("地图图例：" + "、".join(self.entries))


class MapWindow(QDialog):
    """Non-modal, auto-refreshing local map window for the player."""

    closed = Signal()

    REFRESH_INTERVAL_MS = 1600
    RESULT_POLL_MS = 40

    def __init__(
        self,
        world,
        canvas,
        parent: QWidget | None = None,
        *,
        fetch=None,
        refresh_interval_ms: int = REFRESH_INTERVAL_MS,
    ) -> None:
        super().__init__(parent)
        self._world = world
        self._canvas_source = canvas
        self._fetch = fetch if fetch is not None else world.fetch_map
        self._refresh_interval_ms = max(50, int(refresh_interval_ms))
        self._state: dict | None = None
        self._solar_source: SolarSnapshot | None = None
        self._solar_clock = _SolarUiClock()
        self._closed = False
        self._generation = 0
        self._fetch_in_flight = False
        self._results: queue.Queue = queue.Queue()
        self.setModal(False)
        self.setWindowTitle(f"本地地图 · {getattr(world, 'name', '')}")
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.resize(1040, 760)
        self.setMinimumSize(860, 600)

        root = QVBoxLayout(self)
        root.setContentsMargins(16, 12, 16, 14)
        root.setSpacing(8)
        header = QHBoxLayout()
        self.title_label = QLabel("本地地图", self)
        self.title_label.setObjectName("mapTitle")
        self.title_label.setTextFormat(Qt.TextFormat.PlainText)
        header.addWidget(self.title_label)
        header.addStretch(1)
        self.close_hint_label = QLabel("按 M 或 Esc 关闭", self)
        self.close_hint_label.setObjectName("mapCloseHint")
        self.close_hint_label.setTextFormat(Qt.TextFormat.PlainText)
        header.addWidget(self.close_hint_label)
        root.addLayout(header)

        self.info_label = QLabel("", self)
        self.info_label.setObjectName("mapInfo")
        self.info_label.setTextFormat(Qt.TextFormat.PlainText)
        self.info_label.setWordWrap(True)
        root.addWidget(self.info_label)

        self.map_canvas = MapCanvas(
            getattr(canvas, "_tile_pixmaps", {}),
            getattr(canvas, "_appearances", {}),
            self,
        )
        root.addWidget(self.map_canvas, 1)
        self.legend = MapLegendWidget(
            getattr(canvas, "_appearances", {}),
            getattr(canvas, "_tile_pixmaps", {}),
            self,
        )
        root.addWidget(self.legend)

        footer = QHBoxLayout()
        self.status_label = QLabel("正在获取地图…", self)
        self.status_label.setObjectName("mapStatus")
        self.status_label.setTextFormat(Qt.TextFormat.PlainText)
        self.status_label.setWordWrap(True)
        footer.addWidget(self.status_label, 1)
        self.refresh_button = QPushButton("立即刷新", self)
        self.refresh_button.setObjectName("button")
        self.refresh_button.setAutoDefault(False)
        self.refresh_button.setDefault(False)
        self.refresh_button.clicked.connect(self._request_refresh)
        footer.addWidget(self.refresh_button)
        root.addLayout(footer)
        self.setStyleSheet(self._stylesheet())

        self._result_timer = QTimer(self)
        self._result_timer.setInterval(self.RESULT_POLL_MS)
        self._result_timer.timeout.connect(self._drain_results)
        self._refresh_timer = QTimer(self)
        self._refresh_timer.setInterval(self._refresh_interval_ms)
        self._refresh_timer.timeout.connect(self._request_refresh)
        self._solar_timer = QTimer(self)
        self._solar_timer.setInterval(SOLAR_REFRESH_MS)
        self._solar_timer.timeout.connect(self._refresh_solar)
        self._update_info()

    @staticmethod
    def _stylesheet() -> str:
        return """
        QDialog { background-color: #0b120e; color: #d8e4db; }
        QLabel#mapTitle { color: #f1f7f2; font-family: 'Segoe UI', 'Microsoft YaHei UI'; font-size: 15pt; font-weight: 600; }
        QLabel#mapCloseHint { color: #ffd992; background-color: #19261e; border: 1px solid #3a5243; border-radius: 10px; padding: 4px 10px; }
        QLabel#mapInfo { color: #d8e5da; font-family: 'Segoe UI', 'Microsoft YaHei UI'; font-size: 9.5pt; }
        QLabel#mapStatus { color: #a9e6bf; font-family: 'Segoe UI', 'Microsoft YaHei UI'; font-size: 9pt; }
        QLabel#mapLegendTitle { color: #a9c2b0; font-family: 'Segoe UI', 'Microsoft YaHei UI'; font-size: 8.5pt; font-weight: 600; }
        QLabel#mapLegendLabel { color: #d8e5da; font-family: 'Segoe UI', 'Microsoft YaHei UI'; font-size: 8.5pt; }
        QFrame#mapLegend { background-color: #0d1711; border: 1px solid #22382c; border-radius: 8px; }
        """

    def showEvent(self, event) -> None:  # noqa: N802 - Qt API name
        super().showEvent(event)
        self._closed = False
        self._result_timer.start()
        self._refresh_timer.start()
        self._solar_timer.start()
        self._request_refresh()
        self.setFocus()

    def _request_refresh(self) -> bool:
        if self._closed or self._fetch_in_flight:
            return False
        self._fetch_in_flight = True
        self._generation += 1
        generation = self._generation
        fetch = self._fetch

        def run() -> None:
            try:
                state = fetch()
            except Exception as error:  # noqa: BLE001 - shown by the UI thread
                self._results.put((generation, None, error))
            else:
                self._results.put((generation, state, None))

        if self._state is None:
            self.status_label.setStyleSheet("color: #cfe3d5;")
            self.status_label.setText("正在获取地图…")
            self.map_canvas.set_message("正在获取地图…")
        else:
            self.status_label.setStyleSheet("color: #cfe3d5;")
            self.status_label.setText("正在刷新地图…")
        threading.Thread(
            target=run,
            name="adventure-map-fetch",
            daemon=True,
        ).start()
        return True

    def _drain_results(self) -> None:
        while True:
            try:
                generation, state, error = self._results.get_nowait()
            except queue.Empty:
                return
            if generation != self._generation or self._closed:
                continue
            self._fetch_in_flight = False
            if error is not None:
                self._show_map_error(error)
                continue
            try:
                self._apply_state(state)
            except Exception as error:  # noqa: BLE001 - malformed server payload
                self._show_map_error(error)

    def _apply_state(self, state) -> None:
        if not isinstance(state, dict):
            raise ValueError("地图数据不是对象")
        view = state.get("view")
        if not isinstance(view, dict):
            raise ValueError("地图数据缺少 view")
        width = view.get("width")
        height = view.get("height")
        x0 = view.get("x0")
        y0 = view.get("y0")
        for label, value in (("width", width), ("height", height), ("x0", x0), ("y0", y0)):
            if isinstance(value, bool) or not isinstance(value, int):
                raise ValueError(f"地图数据的 {label} 无效")
        if width < 1 or height < 1:
            raise ValueError("地图范围为空")
        tiles = view.get("tiles")
        if (
            not isinstance(tiles, list)
            or len(tiles) != height
            or any(not isinstance(row, list) or len(row) != width for row in tiles)
        ):
            raise ValueError("地图地块尺寸与范围不一致")
        self_actor = state.get("self")
        if not isinstance(self_actor, dict):
            raise ValueError("地图数据缺少玩家位置")
        self._state = state
        self._solar_source = SolarSnapshot.from_payload(state.get("solar"))
        self.map_canvas.set_state(state)
        self._update_info()
        self.status_label.setStyleSheet("color: #a9e6bf;")
        self.status_label.setText(
            f"已更新：{time.strftime('%H:%M:%S')} · 世界版本 {state.get('revision', '?')} · "
            f"每 {self._refresh_interval_ms / 1000:g} 秒自动刷新"
        )

    def _show_map_error(self, error: BaseException) -> None:
        message = str(error) or error.__class__.__name__
        self.status_label.setStyleSheet("color: #ffb38a;")
        if self._state is None:
            self.status_label.setText(f"地图获取失败：{message}。请稍后重试。")
            self.map_canvas.set_message("地图暂时无法获取")
        else:
            self.status_label.setText(
                f"地图刷新失败：{message}。仍显示上次成功获取的地图。"
            )

    def _update_info(self) -> None:
        world_name = getattr(self._world, "name", "") or "未知世界"
        state = self._state
        if state is None:
            self.info_label.setText(
                f"世界：{world_name}   ·   玩家：等待数据   ·   范围：等待数据"
            )
            self.setWindowTitle(f"本地地图 · {world_name}")
            return
        view = state.get("view") or {}
        self_actor = state.get("self") if isinstance(state.get("self"), dict) else {}
        x0 = int(view.get("x0", 0))
        y0 = int(view.get("y0", 0))
        width = int(view.get("width", 0))
        height = int(view.get("height", 0))
        x = int(self_actor.get("x", 0))
        y = int(self_actor.get("y", 0))
        name = str(self_actor.get("name") or self_actor.get("actorId") or "玩家")
        kind = str(self_actor.get("kind") or "")
        kind_text = {"human": "人类", "ai": "AI"}.get(kind, kind or "未知")
        solar = self._solar_clock.now(self._solar_source)
        solar_text = ""
        if solar is not None:
            period_text = SOLAR_PERIOD_LABELS.get(solar.period, solar.period)
            solar_text = (
                f"   ·   太阳时 {solar.local_clock} · {period_text}"
                f"   ·   纬度 {solar.latitude_degrees:.1f}°"
                f" · 昼长 {solar.day_length_hours:.1f} 小时"
            )
        raw_structures = state.get("structures")
        structure_count = (
            len(raw_structures) if isinstance(raw_structures, (list, tuple)) else 0
        )
        self.info_label.setText(
            f"世界：{state.get('worldName') or world_name}   ·   玩家：{name}（{kind_text}）({x}, {y})   ·   "
            f"范围：{width}×{height} 格   ·   x {x0}…{x0 + width - 1}   ·   y {y0}…{y0 + height - 1}   ·   "
            f"角色 {len(state.get('actors') or ())} / 实体 {len(state.get('entities') or ())}"
            f" / 生物 {len(state.get('creatures') or ())} / 结构 {structure_count}"
            f"   ·   版本 {state.get('revision', '?')}"
            f"{solar_text}"
        )
        self.setWindowTitle(f"本地地图 · {state.get('worldName') or world_name}")

    def _refresh_solar(self) -> None:
        """Advance the map's solar clock, label and tint without a network call."""
        self._update_info()
        self.map_canvas.update()

    def keyPressEvent(self, event) -> None:  # noqa: N802 - Qt API name
        if event.key() in (Qt.Key.Key_M, Qt.Key.Key_Escape):
            event.accept()
            self.reject()
            return
        super().keyPressEvent(event)

    def _stop(self) -> None:
        if self._closed:
            return
        self._closed = True
        self._generation += 1
        self._refresh_timer.stop()
        self._result_timer.stop()
        self._solar_timer.stop()
        self.closed.emit()

    def reject(self) -> None:
        self._stop()
        super().reject()

    def closeEvent(self, event) -> None:  # noqa: N802 - Qt API name
        self._stop()
        super().closeEvent(event)


class _ActorMotion:
    """Visual-only position and walk timeline for one actor.

    World state changes immediately; this helper only smooths what the canvas
    draws. The camera follows the self actor's visual position, and other actors
    are drawn relative to that same visual camera.
    """

    __slots__ = (
        "start_x",
        "start_y",
        "target_x",
        "target_y",
        "started_at",
        "duration",
        "direction_x",
        "direction_y",
        "walk_started",
        "walk_until",
        "walk_scale",
    )

    def __init__(self, x: int, y: int, now: float) -> None:
        self.start_x = self.target_x = float(x)
        self.start_y = self.target_y = float(y)
        self.started_at = now
        self.duration = 0.0
        self.direction_x = 0.0
        self.direction_y = 0.0
        self.walk_started = 0.0
        self.walk_until = 0.0
        self.walk_scale = 1.0

    def retarget(
        self,
        x: int,
        y: int,
        now: float,
        walk_scale: float = 1.0,
    ) -> None:
        target_x, target_y = float(x), float(y)
        if target_x == self.target_x and target_y == self.target_y:
            return
        self.walk_scale = _normalize_walk_scale(walk_scale)
        current_x, current_y = self.position(now)
        delta_x = target_x - current_x
        delta_y = target_y - current_y
        distance = max(abs(delta_x), abs(delta_y))

        self.start_x, self.start_y = current_x, current_y
        self.target_x, self.target_y = target_x, target_y
        self.started_at = now

        if distance <= 1e-9:
            self.duration = 0.0
            self.direction_x = 0.0
            self.direction_y = 0.0
            return

        base_duration = min(
            WALK_ANIM_MAX_SECONDS,
            WALK_ANIM_BASE_SECONDS + WALK_ANIM_SECONDS_PER_CELL * distance,
        )
        # Wading slows only the client-side visual timeline; the server's
        # position and move timing are untouched.
        self.duration = base_duration * self.walk_scale
        self.direction_x = 1.0 if delta_x > 0 else (-1.0 if delta_x < 0 else 0.0)
        self.direction_y = 1.0 if delta_y > 0 else (-1.0 if delta_y < 0 else 0.0)
        if now >= self.walk_until:
            self.walk_started = now
        self.walk_until = max(
            self.walk_until,
            now + self.duration + WALK_ANIM_HOLD_SECONDS,
        )

    def position(self, now: float) -> tuple[float, float]:
        if self.duration <= 0.0:
            return self.target_x, self.target_y
        progress = (now - self.started_at) / self.duration
        if progress <= 0.0:
            return self.start_x, self.start_y
        if progress >= 1.0:
            return self.target_x, self.target_y
        eased = progress * progress * (3.0 - 2.0 * progress)
        return (
            self.start_x + (self.target_x - self.start_x) * eased,
            self.start_y + (self.target_y - self.start_y) * eased,
        )

    def walk_phase(self, now: float) -> float:
        """Return this actor's own gait phase, advanced slower while wading.

        Each motion owns its phase instead of sharing one global phase, so two
        actors that entered different terrain animate at different speeds.
        """
        elapsed = max(0.0, now - self.walk_started)
        rate = WALK_ANIM_CYCLE_RADIANS_PER_SECOND / self.walk_scale
        return elapsed * rate

    def walk_amount(self, now: float) -> float:
        if now >= self.walk_until:
            return 0.0
        elapsed = max(0.0, now - self.walk_started)
        remaining = max(0.0, self.walk_until - now)
        return min(
            1.0,
            elapsed / WALK_ANIM_FADE_IN_SECONDS,
            remaining / WALK_ANIM_FADE_OUT_SECONDS,
        )

    def is_animating(self, now: float) -> bool:
        return now < self.started_at + self.duration or now < self.walk_until


class GameCanvas(QWidget):
    worldChanged = Signal()
    worldError = Signal(str)
    chunkBordersChanged = Signal(bool)
    movementBlocked = Signal(str)
    #: Local inventory controls: the window owns the inventory UI state.
    interactRequested = Signal()
    inventoryPanelToggled = Signal()
    handSelectionChanged = Signal(str, int)
    useItemRequested = Signal(str)
    restToggleRequested = Signal()
    sleepToggleRequested = Signal()
    bodyPanelToggled = Signal()
    mapRequested = Signal()
    chatRequested = Signal()

    def __init__(
        self,
        world: RemoteWorld,
        parent: QWidget | None = None,
        *,
        session: ClientSession | None = None,
    ) -> None:
        super().__init__(parent)
        self.world = world
        self.session = session
        self._self_id = world.actor_id
        self.show_chunk_borders = False
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setMinimumSize(CELL_SIZE * 20, CELL_SIZE * 12)
        self.setAttribute(Qt.WidgetAttribute.WA_OpaquePaintEvent, True)

        self._tile_scale = max(1, math.ceil(self.devicePixelRatioF()))
        self._appearances = get_generator_appearance(world.generator)
        self._tile_pixmaps = self._build_tile_pixmaps()
        self._structure_pixmaps = self._build_structure_pixmaps()
        self._chunk_label_font = QFontDatabase.systemFont(QFontDatabase.SystemFont.FixedFont)
        self._chunk_label_font.setPixelSize(11)
        self._name_font = QFont("Microsoft YaHei UI", 8)
        self._bubble_name_font = QFont("Microsoft YaHei UI", 8)
        self._bubble_name_font.setBold(True)
        self._bubble_font = QFont("Microsoft YaHei UI", 9)

        self._motion_timer = QTimer(self)
        self._motion_timer.setInterval(WALK_ANIM_FRAME_MS)
        self._motion_timer.timeout.connect(self._on_motion_tick)
        self._held_move_keys: set[int] = set()
        self._move_repeat_timer = QTimer(self)
        self._move_repeat_timer.setSingleShot(True)
        self._move_repeat_timer.timeout.connect(self._repeat_held_move)
        self._ambient_timer = QTimer(self)
        self._ambient_timer.setInterval(AMBIENT_ANIM_FRAME_MS)
        self._ambient_timer.timeout.connect(self._on_ambient_tick)
        self._solar_clock = _SolarUiClock()
        self._reset_motions()

    def sizeHint(self) -> QSize:
        return QSize(CELL_SIZE * 33, CELL_SIZE * 20)

    def view_size(self) -> tuple[int, int]:
        return max(1, self.width() // CELL_SIZE), max(1, self.height() // CELL_SIZE)

    def grid_metrics(self) -> tuple[int, int, int, int]:
        cols, rows = self.view_size()
        offset_x = (self.width() - cols * CELL_SIZE) // 2
        offset_y = (self.height() - rows * CELL_SIZE) // 2
        return cols, rows, offset_x, offset_y

    def ensure_view(self) -> None:
        if self.world is None:
            return
        cols, rows = self.view_size()
        if self.session is not None:
            # The session/worker owns all network traffic; this only asks for
            # a fresh periodic view and never waits for the server here.
            self.session.set_view_size(cols, rows)
            self.session.request_view()
        else:
            try:
                self.world.refresh_view(cols, rows)
            except (WorldError, OSError) as error:
                self.worldError.emit(str(error))
        self.update()
        self.worldChanged.emit()

    def set_world(self, world: RemoteWorld) -> None:
        self.world = world
        self._self_id = world.actor_id
        self._reset_motions()
        self.ensure_view()

    def _reset_motions(self) -> None:
        now = time.monotonic()
        self._motions = {
            actor.actor_id: _ActorMotion(actor.x, actor.y, now)
            for actor in getattr(self.world, "actors", ())
        }
        self._motion_timer.stop()
        ambient = getattr(self, "_ambient_timer", None)
        if ambient is not None:
            ambient.stop()
        self._creature_motions: dict[str, _ActorMotion] = {}
        self._held_move_keys.clear()
        self._move_repeat_timer.stop()

    def _sync_creature_motions(self, now: float) -> None:
        creatures = getattr(self.world, "creatures", ()) or ()
        present: set[str] = set()
        for creature in creatures:
            creature_id = _creature_identity(creature)
            if creature_id == "":
                continue
            present.add(creature_id)
            motion = self._creature_motions.get(creature_id)
            if motion is None:
                self._creature_motions[creature_id] = _ActorMotion(
                    creature.x, creature.y, now
                )
                continue
            old_target = (round(motion.target_x), round(motion.target_y))
            if old_target != (int(creature.x), int(creature.y)):
                motion.retarget(creature.x, creature.y, now)
        for creature_id in list(self._creature_motions):
            if creature_id not in present:
                del self._creature_motions[creature_id]

    def _on_ambient_tick(self) -> None:
        self.update()

    def _walk_scale_for_path(
        self,
        start: tuple[int, int],
        end: tuple[int, int],
    ) -> float:
        """Return the slowest walk scale along the straight path start -> end.

        Reads the client's cached view through ``world.tile_code`` and the
        generator appearance metadata; it never mutates world state.
        """
        scale = 1.0
        for x, y in _path_cells(start, end):
            try:
                code = int(self.world.tile_code(x, y))
            except (WorldError, OSError, ValueError, TypeError):
                continue
            terrain_id = code // VARIANTS_PER_TERRAIN
            appearance = self._appearances.get(terrain_id)
            if appearance is not None:
                scale = max(scale, appearance.walk_animation_scale)
        return _normalize_walk_scale(scale)

    def _sync_motion_targets(self, now: float) -> None:
        present: set[str] = set()
        for actor in getattr(self.world, "actors", ()):
            present.add(actor.actor_id)
            motion = self._motions.get(actor.actor_id)
            if motion is None:
                # A newly seen actor starts settled at its current cell.
                self._motions[actor.actor_id] = _ActorMotion(actor.x, actor.y, now)
                continue
            old_target = (round(motion.target_x), round(motion.target_y))
            new_target = (int(actor.x), int(actor.y))
            if new_target == old_target:
                continue
            walk_scale = self._walk_scale_for_path(old_target, new_target)
            motion.retarget(actor.x, actor.y, now, walk_scale)
        for actor_id in list(self._motions):
            if actor_id not in present:
                del self._motions[actor_id]

    def _motion_active(self, now: float) -> bool:
        return any(motion.is_animating(now) for motion in self._motions.values())

    def _on_motion_tick(self) -> None:
        now = time.monotonic()
        self.update()
        if not self._motion_active(now):
            self._motion_timer.stop()

    def set_show_chunk_borders(self, value: bool) -> None:
        self.show_chunk_borders = bool(value)
        self.update()

    def toggle_chunk_borders(self) -> None:
        self.show_chunk_borders = not self.show_chunk_borders
        self.chunkBordersChanged.emit(self.show_chunk_borders)
        self.update()

    def _held_direction(self) -> tuple[int, int]:
        """Return the combined direction of all currently held keys."""
        horizontal = 0
        vertical = 0
        for key in self._held_move_keys:
            dx, dy = DIRECTIONS[key]
            horizontal += dx
            vertical += dy
        return (
            (horizontal > 0) - (horizontal < 0),
            (vertical > 0) - (vertical < 0),
        )

    def _send_move(self, direction: tuple[int, int]) -> dict | None:
        cols, rows = self.view_size()
        try:
            response = self.world.command({
                "action": "move",
                "dx": direction[0],
                "dy": direction[1],
            })
            self.world.refresh_view(cols, rows)
            result = response.get("result") or {}
        except (WorldError, OSError) as error:
            self.worldError.emit(str(error))
            result = None
        if result is not None:
            if int(result.get("moved", 0)) == 0:
                blocked = result.get("blockedBy") or {}
                if blocked.get("kind") == "actor":
                    self.movementBlocked.emit(
                        f"{blocked.get('name') or '其他角色'} 挡住了去路"
                    )
                elif blocked.get("kind") == "terrain":
                    self.movementBlocked.emit("地形挡住了去路")
            self._sync_motion_targets(time.monotonic())
        self.update()
        self.worldChanged.emit()
        return result

    def _schedule_held_move(self) -> None:
        """Schedule the next held-key step for when this step finishes."""
        if not self._held_move_keys:
            return
        now = time.monotonic()
        motion = self._motions.get(self._self_id)
        remaining = 0.0
        if motion is not None:
            remaining = motion.started_at + motion.duration - now
        if remaining <= 0.0:
            # No pending motion was observed; wait for a normal single-cell
            # animation rather than sending a burst of commands.
            remaining = WALK_ANIM_BASE_SECONDS + WALK_ANIM_SECONDS_PER_CELL
        self._move_repeat_timer.start(
            max(1, int(math.ceil(remaining * 1000.0)))
        )

    def _repeat_held_move(self) -> None:
        """Send one step for the currently held direction keys.

        The OS key auto-repeat is deliberately ignored.  Repeating is driven
        by a single-shot timer scheduled from the visual step duration, so a
        held key dispatches one command per completed (or nearly completed)
        animation instead of flooding the client with commands that retarget
        the motion every few milliseconds.
        """
        self._move_repeat_timer.stop()
        if not self._held_move_keys:
            return
        direction = self._held_direction()
        if direction == (0, 0):
            return
        if self.session is not None:
            # Predict locally and let the background worker confirm/correct.
            # Rejected requests only schedule a local retry; they never touch
            # the network themselves.
            decision = self.session.try_step(*direction)
            if decision.accepted:
                self._sync_motion_targets(time.monotonic())
                self.update()
                self.worldChanged.emit()
                self._schedule_held_move()
            elif decision.retry_after_seconds is not None:
                self._move_repeat_timer.start(
                    max(
                        1,
                        int(
                            math.ceil(
                                decision.retry_after_seconds * 1000.0
                            )
                        ),
                    )
                )
            return
        result = self._send_move(direction)
        if result is None:
            return
        if int(result.get("moved", 0)) > 0:
            self._schedule_held_move()
            return
        blocked = result.get("blockedBy") or {}
        if blocked.get("kind") == "actor":
            # A movable actor may clear the cell; retry at a low rate.
            self._move_repeat_timer.start(MOVE_BLOCKED_RETRY_MS)

    def keyPressEvent(self, event) -> None:  # noqa: N802 - Qt API name
        key = event.key()
        modifiers = event.modifiers()
        if modifiers == Qt.KeyboardModifier.NoModifier:
            # Inventory controls use keys that were not bound before; movement
            # keys, C and F1 keep their existing handling below.
            if key == Qt.Key.Key_E:
                event.accept()
                if not event.isAutoRepeat():
                    self.interactRequested.emit()
                return
            if key in (Qt.Key.Key_Tab, Qt.Key.Key_I):
                event.accept()
                if not event.isAutoRepeat():
                    self.inventoryPanelToggled.emit()
                return
            if key == Qt.Key.Key_F:
                event.accept()
                if not event.isAutoRepeat():
                    self.useItemRequested.emit("right")
                return
            if key == Qt.Key.Key_R:
                event.accept()
                if not event.isAutoRepeat():
                    self.restToggleRequested.emit()
                return
            if key == Qt.Key.Key_H:
                event.accept()
                if not event.isAutoRepeat():
                    self.bodyPanelToggled.emit()
                return
            if key == Qt.Key.Key_M:
                event.accept()
                if not event.isAutoRepeat():
                    self.mapRequested.emit()
                return
            if key in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
                event.accept()
                if not event.isAutoRepeat():
                    self.chatRequested.emit()
                return
            key_value = int(key)
            if int(Qt.Key.Key_1) <= key_value < int(Qt.Key.Key_1) + HAND_SIZE:
                event.accept()
                if not event.isAutoRepeat():
                    self.handSelectionChanged.emit(
                        "right", key_value - int(Qt.Key.Key_1)
                    )
                return
        if modifiers == Qt.KeyboardModifier.ControlModifier:
            # Ctrl is an exact match: extra Shift/Alt means a different chord.
            if key == Qt.Key.Key_F:
                event.accept()
                if not event.isAutoRepeat():
                    self.useItemRequested.emit("left")
                return
            if key == Qt.Key.Key_R:
                event.accept()
                if not event.isAutoRepeat():
                    self.sleepToggleRequested.emit()
                return
            key_value = int(key)
            if int(Qt.Key.Key_1) <= key_value < int(Qt.Key.Key_1) + HAND_SIZE:
                event.accept()
                if not event.isAutoRepeat():
                    self.handSelectionChanged.emit(
                        "left", key_value - int(Qt.Key.Key_1)
                    )
                return
        if key == Qt.Key.Key_C and modifiers == Qt.KeyboardModifier.NoModifier:
            if not event.isAutoRepeat():
                self.toggle_chunk_borders()
            event.accept()
            return
        if key in DIRECTIONS:
            if modifiers & _MOVE_BLOCKING_MODIFIERS:
                super().keyPressEvent(event)
                return
            event.accept()
            if event.isAutoRepeat():
                # The repeat timer owns held-key movement; Qt's platform key
                # repeat would otherwise queue commands much faster than the
                # walk animation can consume them.
                return
            self._held_move_keys.add(key)
            if self._held_direction() == (0, 0):
                self._move_repeat_timer.stop()
            else:
                self._repeat_held_move()
            return
        super().keyPressEvent(event)

    def keyReleaseEvent(self, event) -> None:  # noqa: N802 - Qt API name
        if event.key() in DIRECTIONS:
            event.accept()
            if event.isAutoRepeat():
                return
            self._held_move_keys.discard(event.key())
            if self._held_direction() != (0, 0):
                if not self._move_repeat_timer.isActive():
                    self._repeat_held_move()
            else:
                self._move_repeat_timer.stop()
            return
        super().keyReleaseEvent(event)

    def focusOutEvent(self, event) -> None:  # noqa: N802 - Qt API name
        self._held_move_keys.clear()
        self._move_repeat_timer.stop()
        super().focusOutEvent(event)

    def resizeEvent(self, event) -> None:  # noqa: N802 - Qt API name
        super().resizeEvent(event)
        self.ensure_view()

    def showEvent(self, event) -> None:  # noqa: N802 - Qt API name
        super().showEvent(event)
        self.ensure_view()

    def hideEvent(self, event) -> None:  # noqa: N802 - Qt API name
        self._reset_motions()
        super().hideEvent(event)

    # -------------------------------------------------------------- tile painting

    def _build_tile_pixmaps(self) -> dict[int, QPixmap]:
        return load_terrain_pixmaps(
            self._appearances, cell_pixels=CELL_SIZE * self._tile_scale
        )

    def _draw_player(
        self,
        painter: QPainter,
        cx: float,
        cy: float,
        *,
        walk_phase: float = 0.0,
        walk_amount: float = 0.0,
        walk_direction: tuple[float, float] = (0.0, 0.0),
    ) -> None:
        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)

        # A short procedural gait: the body bobs and sways, feet alternate,
        # and the lantern swings with the stride. At rest all offsets are zero.
        step = math.sin(walk_phase) * walk_amount
        body_x = cx + step * 0.8
        body_y = cy - abs(step) * 1.7
        direction_x, direction_y = walk_direction
        foot_x = step * 1.5 * direction_x
        foot_y = step * 1.5 * direction_y
        lantern_x = body_x + 9.0 - step * 1.8
        lantern_y = body_y + 4.0

        # warm lantern light behind the traveler
        glow = QRadialGradient(QPointF(body_x + 3.0, body_y + 1.0), 30)
        glow.setColorAt(0.0, QColor(255, 207, 112, 78))
        glow.setColorAt(0.45, QColor(255, 207, 112, 22))
        glow.setColorAt(1.0, QColor(255, 207, 112, 0))
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QBrush(glow))
        painter.drawEllipse(QPointF(body_x + 3.0, body_y + 1.0), 30, 30)

        painter.setBrush(QColor(0, 0, 0, 105))
        painter.drawEllipse(QPointF(cx, cy + 12.0), 9.5, 3.0)

        cloak = QLinearGradient(QPointF(body_x, body_y - 4), QPointF(body_x, body_y + 11))
        cloak.setColorAt(0.0, QColor("#5d86c4"))
        cloak.setColorAt(1.0, QColor("#2b4068"))
        body = QPainterPath()
        body.moveTo(body_x - 7.8, body_y + 10.2)
        body.cubicTo(body_x - 9.3, body_y + 3.6, body_x - 6.9, body_y - 1.2, body_x - 3.8, body_y - 2.8)
        body.lineTo(body_x + 3.8, body_y - 2.8)
        body.cubicTo(body_x + 6.9, body_y - 1.2, body_x + 9.3, body_y + 3.6, body_x + 7.8, body_y + 10.2)
        body.closeSubpath()
        painter.setPen(QPen(QColor("#182a47"), 1.1, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
        painter.setBrush(QBrush(cloak))
        painter.drawPath(body)

        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor("#1b2b3d"))
        painter.drawEllipse(QPointF(cx - 3.2 + foot_x, cy + 10.6 + foot_y), 2.4, 1.5)
        painter.drawEllipse(QPointF(cx + 3.2 - foot_x, cy + 10.6 - foot_y), 2.4, 1.5)

        painter.setBrush(QColor("#f2ad60"))
        painter.drawRoundedRect(QRectF(body_x - 4.5, body_y - 3.3, 9.0, 3.1), 1.3, 1.3)

        painter.setPen(QPen(QColor("#182a47"), 1.0))
        painter.setBrush(QColor("#416594"))
        painter.drawEllipse(QPointF(body_x, body_y - 8.0), 6.1, 6.1)

        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor("#f4d4ae"))
        painter.drawEllipse(QPointF(body_x, body_y - 6.9), 3.9, 4.0)

        painter.setBrush(QColor("#1f2e3a"))
        painter.drawEllipse(QPointF(body_x - 1.35, body_y - 7.0), 0.6, 0.7)
        painter.drawEllipse(QPointF(body_x + 1.35, body_y - 7.0), 0.6, 0.7)

        # tiny lantern hanging from the right hand
        lantern_center = QPointF(lantern_x, lantern_y)
        lantern_glow = QRadialGradient(lantern_center, 15)
        lantern_glow.setColorAt(0.0, QColor(255, 221, 140, 110))
        lantern_glow.setColorAt(0.45, QColor(255, 195, 100, 26))
        lantern_glow.setColorAt(1.0, QColor(255, 195, 100, 0))
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QBrush(lantern_glow))
        painter.drawEllipse(lantern_center, 15, 15)

        painter.setPen(QPen(QColor("#7a5428"), 0.9, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
        painter.drawLine(
            QPointF(body_x + 6.6, body_y + 1.7),
            QPointF(lantern_x - 0.6, lantern_y - 1.1),
        )
        orb = QRadialGradient(QPointF(lantern_x - 0.4, lantern_y - 0.4), 3.0)
        orb.setColorAt(0.0, QColor("#fff0b7"))
        orb.setColorAt(0.55, QColor("#ffd27d"))
        orb.setColorAt(1.0, QColor("#c98634"))
        painter.setPen(QPen(QColor("#7a5428"), 0.8))
        painter.setBrush(QBrush(orb))
        painter.drawEllipse(QPointF(lantern_x, lantern_y), 2.3, 2.3)

        painter.restore()

    def _draw_other_actor_ui(
        self,
        painter: QPainter,
        actor,
        cols: int,
        rows: int,
        offset_x: int,
        offset_y: int,
        grid_rect: QRectF,
        self_screen_x: int,
        self_screen_y: int,
        camera_x: float,
        camera_y: float,
        actor_x: float,
        actor_y: float,
        walk_phase: float,
        walk_amount: float,
        walk_direction: tuple[float, float],
    ) -> None:
        screen_x = actor_x - camera_x
        screen_y = actor_y - camera_y
        center_x = offset_x + (screen_x + 0.5) * CELL_SIZE
        center_y = offset_y + (screen_y + 0.5) * CELL_SIZE
        speech = self.world.speech_for(actor.actor_id)
        self_dx = self_screen_x - screen_x
        self_dy = self_screen_y - screen_y
        self_close = abs(self_dx) <= 3 and abs(self_dy) <= 2

        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        if 0 <= screen_x < cols and 0 <= screen_y < rows:
            if getattr(actor, "kind", "") == "human":
                self._draw_player(
                    painter,
                    center_x,
                    center_y,
                    walk_phase=walk_phase,
                    walk_amount=walk_amount,
                    walk_direction=walk_direction,
                )
            else:
                self._draw_ai_token(
                    painter,
                    center_x,
                    center_y,
                    walk_phase=walk_phase,
                    walk_amount=walk_amount,
                )
            if speech:
                self._draw_speech_bubble(
                    painter,
                    center_x,
                    center_y,
                    grid_rect,
                    actor.name,
                    speech,
                    prefer_below=self_close and self_dy < 0,
                )
            else:
                self._draw_name_tag(
                    painter,
                    center_x,
                    center_y,
                    grid_rect,
                    actor.name,
                    prefer_above=self_close and self_dy > 0,
                )
        else:
            margin = 24.0
            marker_x = max(grid_rect.left() + margin, min(center_x, grid_rect.right() - margin))
            marker_y = max(grid_rect.top() + margin, min(center_y, grid_rect.bottom() - margin))
            if speech:
                self._draw_speech_bubble(painter, marker_x, marker_y, grid_rect, actor.name, speech)
            else:
                self._draw_edge_marker(painter, marker_x, marker_y, grid_rect, actor.name)
        painter.restore()

    def _draw_ai_token(
        self,
        painter: QPainter,
        cx: float,
        cy: float,
        *,
        walk_phase: float = 0.0,
        walk_amount: float = 0.0,
    ) -> None:
        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)

        glow = QRadialGradient(QPointF(cx, cy), 30)
        glow.setColorAt(0.0, QColor(255, 224, 146, 88))
        glow.setColorAt(0.45, QColor(255, 210, 122, 26))
        glow.setColorAt(1.0, QColor(255, 210, 122, 0))
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QBrush(glow))
        painter.drawEllipse(QPointF(cx, cy), 30, 30)

        painter.setBrush(QColor(0, 0, 0, 90))
        painter.drawEllipse(QPointF(cx, cy + 11.8), 8.0, 2.6)

        # Keep the glow and ground shadow fixed; the spirit floats above them.
        step = math.sin(walk_phase) * walk_amount
        painter.save()
        painter.translate(step * 1.0, -abs(step) * 1.9)

        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.setPen(QPen(QColor(255, 222, 147, 205), 1.5))
        painter.drawEllipse(QPointF(cx, cy - 12.0), 5.3, 1.8)

        body = QPainterPath()
        body.moveTo(cx, cy - 8.8)
        body.cubicTo(cx + 7.5, cy - 8.8, cx + 8.4, cy + 0.4, cx + 5.4, cy + 5.2)
        body.cubicTo(cx + 3.8, cy + 7.8, cx + 2.8, cy + 8.2, cx + 2.0, cy + 10.0)
        body.cubicTo(cx + 1.2, cy + 9.1, cx + 0.8, cy + 8.0, cx, cy + 8.2)
        body.cubicTo(cx - 0.8, cy + 8.0, cx - 1.2, cy + 9.1, cx - 2.0, cy + 10.0)
        body.cubicTo(cx - 2.8, cy + 8.2, cx - 3.8, cy + 7.8, cx - 5.4, cy + 5.2)
        body.cubicTo(cx - 8.4, cy + 0.4, cx - 7.5, cy - 8.8, cx, cy - 8.8)
        body.closeSubpath()
        body_gradient = QLinearGradient(QPointF(cx, cy - 9), QPointF(cx, cy + 10))
        body_gradient.setColorAt(0.0, QColor("#fff4c6"))
        body_gradient.setColorAt(0.55, QColor("#ffe29a"))
        body_gradient.setColorAt(1.0, QColor("#eeb15a"))
        painter.setPen(QPen(QColor("#8f622c"), 1.0))
        painter.setBrush(QBrush(body_gradient))
        painter.drawPath(body)

        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(255, 255, 255, 95))
        painter.drawEllipse(QPointF(cx - 2.8, cy - 3.0), 2.2, 1.3)

        painter.setBrush(QColor(242, 141, 96, 80))
        painter.drawEllipse(QPointF(cx - 4.2, cy + 1.4), 1.3, 0.9)
        painter.drawEllipse(QPointF(cx + 4.2, cy + 1.4), 1.3, 0.9)

        painter.setBrush(QColor("#4a3520"))
        painter.drawEllipse(QPointF(cx - 2.4, cy - 1.8), 0.95, 1.25)
        painter.drawEllipse(QPointF(cx + 2.4, cy - 1.8), 0.95, 1.25)
        painter.setBrush(QColor(255, 255, 255, 190))
        painter.drawEllipse(QPointF(cx - 2.6, cy - 2.15), 0.28, 0.38)
        painter.drawEllipse(QPointF(cx + 2.2, cy - 2.15), 0.28, 0.38)

        smile = QPainterPath(QPointF(cx - 1.4, cy + 1.2))
        smile.quadTo(QPointF(cx, cy + 2.4), QPointF(cx + 1.4, cy + 1.2))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.setPen(QPen(QColor("#6f4b26"), 0.85, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
        painter.drawPath(smile)
        painter.restore()
        painter.restore()

    def _draw_name_tag(
        self,
        painter: QPainter,
        cx: float,
        cy: float,
        grid_rect: QRectF,
        name: str,
        *,
        prefer_above: bool = False,
    ) -> None:
        metrics = QFontMetrics(self._name_font)
        width = metrics.horizontalAdvance(name) + 14
        height = metrics.height() + 5
        left = max(grid_rect.left() + 4, min(cx - width / 2, grid_rect.right() - 4 - width))
        if prefer_above and cy - 16 - height >= grid_rect.top() + 4:
            top = cy - 16 - height
        else:
            top = max(grid_rect.top() + 4, min(cy + 13, grid_rect.bottom() - 4 - height))
        rect = QRectF(left, top, width, height)
        painter.setFont(self._name_font)
        painter.setPen(QPen(QColor(255, 215, 140, 55), 1.0))
        painter.setBrush(QColor(9, 16, 11, 195))
        painter.drawRoundedRect(rect, 6, 6)
        painter.setPen(QColor(255, 234, 193))
        painter.drawText(rect, Qt.AlignmentFlag.AlignCenter, name)

    def _draw_edge_marker(self, painter: QPainter, x: float, y: float, grid_rect: QRectF, name: str) -> None:
        metrics = QFontMetrics(self._name_font)
        width = metrics.horizontalAdvance(name) + 26
        height = metrics.height() + 6
        left = max(grid_rect.left() + 4, min(x - width / 2, grid_rect.right() - 4 - width))
        top = max(grid_rect.top() + 4, min(y - height / 2, grid_rect.bottom() - 4 - height))
        rect = QRectF(left, top, width, height)
        painter.setPen(QPen(QColor(255, 215, 140, 90), 1.0))
        painter.setBrush(QColor(9, 16, 11, 215))
        painter.drawRoundedRect(rect, 7, 7)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(255, 220, 148))
        painter.drawEllipse(QPointF(left + 10, top + height / 2), 2.4, 2.4)
        painter.setPen(QColor(255, 234, 193))
        painter.setFont(self._name_font)
        painter.drawText(rect.adjusted(17, 0, 0, 0), Qt.AlignmentFlag.AlignCenter, name)

    def _draw_speech_bubble(
        self,
        painter: QPainter,
        cx: float,
        cy: float,
        grid_rect: QRectF,
        name: str,
        text: str,
        *,
        prefer_below: bool = False,
    ) -> None:
        header_metrics = QFontMetrics(self._bubble_name_font)
        message_metrics = QFontMetrics(self._bubble_font)
        wrap_flags = int(Qt.TextFlag.TextWordWrap)
        max_message_width = 230
        message_bounds = message_metrics.boundingRect(
            QRect(0, 0, max_message_width, 1000),
            wrap_flags,
            text,
        )
        header_width = header_metrics.horizontalAdvance(name)
        content_width = max(header_width, min(max_message_width, message_bounds.width()), 24)
        padding_x = 11
        padding_top = 7
        padding_bottom = 9
        gap = 2
        header_height = header_metrics.height()
        message_height = message_bounds.height()
        width = content_width + padding_x * 2
        height = padding_top + header_height + gap + message_height + padding_bottom

        above_top = cy - 20 - height
        below_top = cy + 22
        above_fits = above_top >= grid_rect.top() + 8
        below_fits = below_top + height <= grid_rect.bottom() - 8
        if prefer_below:
            if below_fits or not above_fits:
                below = True
                top = below_top
            else:
                below = False
                top = above_top
        else:
            if above_fits or not below_fits:
                below = False
                top = above_top
            else:
                below = True
                top = below_top
        left = max(grid_rect.left() + 8, min(cx - width / 2, grid_rect.right() - 8 - width))
        top = max(grid_rect.top() + 8, min(top, grid_rect.bottom() - 8 - height))
        rect = QRectF(left, top, width, height)

        bubble = QPainterPath()
        bubble.addRoundedRect(rect, 10, 10)
        tail_x = max(rect.left() + 12, min(cx, rect.right() - 12))
        tail = QPainterPath()
        if below:
            tail.moveTo(tail_x - 5, rect.top())
            tail.lineTo(tail_x + 5, rect.top())
            tail.lineTo(tail_x, rect.top() - 7)
        else:
            tail.moveTo(tail_x - 5, rect.bottom())
            tail.lineTo(tail_x + 5, rect.bottom())
            tail.lineTo(tail_x, rect.bottom() + 7)
        tail.closeSubpath()
        speech_path = bubble.united(tail)
        painter.setPen(QPen(QColor(255, 215, 132, 120), 1.0))
        painter.setBrush(QColor(9, 15, 11, 238))
        painter.drawPath(speech_path)

        header_rect = QRectF(left + padding_x, top + padding_top, content_width, header_height)
        message_rect = QRectF(
            left + padding_x,
            top + padding_top + header_height + gap,
            content_width,
            message_height,
        )
        painter.setFont(self._bubble_name_font)
        painter.setPen(QColor("#ffd992"))
        painter.drawText(
            header_rect,
            Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
            name,
        )
        painter.setFont(self._bubble_font)
        painter.setPen(QColor("#fff3d6"))
        painter.drawText(message_rect, wrap_flags, text)

    def _draw_chunk_labels(
        self,
        painter: QPainter,
        camera_x: float,
        camera_y: float,
        cols: int,
        rows: int,
        offset_x: int,
        offset_y: int,
    ) -> None:
        chunk_x0 = math.floor(camera_x / CHUNK_SIZE)
        chunk_y0 = math.floor(camera_y / CHUNK_SIZE)
        chunk_x1 = math.floor((camera_x + cols - 1) / CHUNK_SIZE)
        chunk_y1 = math.floor((camera_y + rows - 1) / CHUNK_SIZE)
        metrics = QFontMetrics(self._chunk_label_font)
        painter.setFont(self._chunk_label_font)
        for cy in range(chunk_y0, chunk_y1 + 1):
            for cx in range(chunk_x0, chunk_x1 + 1):
                chunk_left = offset_x + (cx * CHUNK_SIZE - camera_x) * CELL_SIZE
                chunk_top = offset_y + (cy * CHUNK_SIZE - camera_y) * CELL_SIZE
                chunk_right = chunk_left + CHUNK_SIZE * CELL_SIZE
                text = f"{cx}, {cy}"
                width = metrics.horizontalAdvance(text) + 14
                height = metrics.height() + 6
                label_x = chunk_right - width - 8
                label_y = chunk_top + 8
                if label_x < offset_x + 2 or label_y < offset_y + 2:
                    continue
                if label_x + width > offset_x + cols * CELL_SIZE or label_y + height > offset_y + rows * CELL_SIZE - 2:
                    continue
                rect = QRectF(label_x, label_y, width, height)
                painter.setPen(QPen(CHUNK_LABEL_BORDER, 1))
                painter.setBrush(CHUNK_LABEL_BACKGROUND)
                painter.drawRoundedRect(rect, 6, 6)
                painter.setPen(CHUNK_LABEL_TEXT)
                painter.drawText(rect, Qt.AlignmentFlag.AlignCenter, text)

    # -------------------------------------------------------------- structure blocks

    def _build_structure_pixmaps(self) -> dict[tuple[str, int], QPixmap]:
        """Load every pre-rendered structure-block variant as a cell pixmap."""
        return load_structure_pixmaps(cell_pixels=CELL_SIZE * self._tile_scale)

    def _draw_structures(
        self,
        painter: QPainter,
        camera_x: float,
        camera_y: float,
        offset_x: int,
        offset_y: int,
        cols: int,
        rows: int,
    ) -> None:
        """Draw visible structure blocks in the terrain layer, under scenery."""
        structures = getattr(self.world, "structures", None)
        if not isinstance(structures, (tuple, list)) or not structures:
            return
        min_x = math.floor(camera_x) - 1
        max_x = math.floor(camera_x) + cols + 1
        min_y = math.floor(camera_y) - 1
        max_y = math.floor(camera_y) + rows + 1
        drawables: list[tuple[int, int, int, str, int]] = []
        for block in structures:
            kind = str(getattr(block, "kind", ""))
            variants = _STRUCTURE_VARIANTS.get(kind)
            if variants is None:
                continue
            try:
                x = int(getattr(block, "x"))
                y = int(getattr(block, "y"))
                variant = int(getattr(block, "variant", 0))
            except (AttributeError, TypeError, ValueError):
                continue
            if not (min_x <= x <= max_x and min_y <= y <= max_y):
                continue
            layer = 1 if kind in (WALL_KIND, PILLAR_KIND) else 0
            drawables.append((layer, y, x, kind, variant % variants))
        if not drawables:
            return
        drawables.sort()
        painter.save()
        painter.setClipRect(
            QRectF(offset_x, offset_y, cols * CELL_SIZE, rows * CELL_SIZE)
        )
        for _layer, y, x, kind, variant in drawables:
            pixmap = self._structure_pixmaps.get((kind, variant))
            if pixmap is None or pixmap.isNull():
                continue
            target = QRectF(
                offset_x + (x - camera_x) * CELL_SIZE,
                offset_y + (y - camera_y) * CELL_SIZE,
                CELL_SIZE,
                CELL_SIZE,
            )
            painter.drawPixmap(
                target,
                pixmap,
                QRectF(0.0, 0.0, pixmap.width(), pixmap.height()),
            )
        painter.restore()

    # -------------------------------------------------------------- world entities / creatures

    def _draw_scenery(
        self,
        painter: QPainter,
        now: float,
        camera_x: float,
        camera_y: float,
        offset_x: int,
        offset_y: int,
        cols: int,
        rows: int,
    ) -> None:
        entities = getattr(self.world, "entities", ()) or ()
        min_x = math.floor(camera_x) - 1
        max_x = math.floor(camera_x) + cols + 1
        min_y = math.floor(camera_y) - 1
        max_y = math.floor(camera_y) + rows + 1
        structures: list[object] = []
        bushes: list[object] = []
        trees: list[object] = []
        for entity in entities:
            x = int(getattr(entity, "x", 0))
            y = int(getattr(entity, "y", 0))
            if not (min_x <= x <= max_x and min_y <= y <= max_y):
                continue
            kind = str(getattr(entity, "kind", ""))
            if kind in ("rock", "stump"):
                structures.append(entity)
            elif kind == "raspberry_bush":
                bushes.append(entity)
            elif kind == "tree":
                trees.append(entity)
        structures.sort(
            key=lambda e: (
                int(getattr(e, "y", 0)),
                int(getattr(e, "x", 0)),
                _entity_identity(e),
            )
        )
        bushes.sort(
            key=lambda e: (
                int(getattr(e, "y", 0)),
                int(getattr(e, "x", 0)),
                _entity_identity(e),
            )
        )
        trees.sort(
            key=lambda e: (
                int(getattr(e, "y", 0)),
                int(getattr(e, "x", 0)),
                _entity_identity(e),
            )
        )
        for entity in structures:
            entity_x = offset_x + (entity.x - camera_x + 0.5) * CELL_SIZE
            entity_y = offset_y + (entity.y - camera_y + 0.5) * CELL_SIZE
            if str(getattr(entity, "kind", "")) == "rock":
                self._draw_rock(painter, entity_x, entity_y, entity, now)
            else:
                self._draw_stump(painter, entity_x, entity_y, entity, now)
        for entity in bushes:
            entity_x = offset_x + (entity.x - camera_x + 0.5) * CELL_SIZE
            entity_y = offset_y + (entity.y - camera_y + 0.5) * CELL_SIZE
            self._draw_raspberry_bush(painter, entity_x, entity_y, entity, now)
        for entity in trees:
            entity_x = offset_x + (entity.x - camera_x + 0.5) * CELL_SIZE
            entity_y = offset_y + (entity.y - camera_y + 0.5) * CELL_SIZE
            self._draw_tree(painter, entity_x, entity_y, entity, now)

    def _visible_creature_draws(
        self,
        kinds: tuple[str, ...],
        now: float,
        camera_x: float,
        camera_y: float,
        offset_x: int,
        offset_y: int,
        cols: int,
        rows: int,
    ) -> list[tuple[str, object, _ActorMotion, float, float, float, float]]:
        items: list[tuple[str, object, _ActorMotion, float, float, float, float]] = []
        for creature in getattr(self.world, "creatures", ()) or ():
            kind = str(getattr(creature, "kind", ""))
            if kind not in kinds:
                continue
            motion = self._creature_motions.get(_creature_identity(creature))
            if motion is None:
                continue
            position_x, position_y = motion.position(now)
            if not (
                -1.0 <= position_x - camera_x <= cols + 1
                and -1.0 <= position_y - camera_y <= rows + 1
            ):
                continue
            center_x = offset_x + (position_x - camera_x + 0.5) * CELL_SIZE
            center_y = offset_y + (position_y - camera_y + 0.5) * CELL_SIZE
            items.append(
                (
                    kind,
                    creature,
                    motion,
                    center_x,
                    center_y,
                    position_y,
                    position_x,
                )
            )
        items.sort(key=lambda item: (item[5], item[6], _creature_identity(item[1])))
        return items

    def _draw_ground_creatures(
        self,
        painter: QPainter,
        now: float,
        camera_x: float,
        camera_y: float,
        offset_x: int,
        offset_y: int,
        cols: int,
        rows: int,
    ) -> None:
        for kind, creature, motion, center_x, center_y, _py, _px in (
            self._visible_creature_draws(
                ("rabbit", "fox"),
                now,
                camera_x,
                camera_y,
                offset_x,
                offset_y,
                cols,
                rows,
            )
        ):
            if kind == "rabbit":
                self._draw_rabbit(painter, center_x, center_y, creature, now, motion)
            else:
                self._draw_fox(painter, center_x, center_y, creature, now, motion)

    def _draw_campfires(
        self,
        painter: QPainter,
        camera_x: float,
        camera_y: float,
        offset_x: int,
        offset_y: int,
        cols: int,
        rows: int,
    ) -> None:
        """Draw the lit campfires from the latest view (state-only markers)."""
        campfires = getattr(self.world, "campfires", ()) or ()
        try:
            fires = tuple(campfires)
        except TypeError:
            return
        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        for campfire in fires:
            try:
                world_x = int(getattr(campfire, "x"))
                world_y = int(getattr(campfire, "y"))
            except (AttributeError, TypeError, ValueError):
                continue
            if not (
                camera_x - 1 <= world_x <= camera_x + cols + 1
                and camera_y - 1 <= world_y <= camera_y + rows + 1
            ):
                continue
            screen_x = offset_x + (world_x - camera_x) * CELL_SIZE
            screen_y = offset_y + (world_y - camera_y) * CELL_SIZE
            self._paint_campfire(
                painter, QRectF(screen_x, screen_y, CELL_SIZE, CELL_SIZE)
            )
        painter.restore()

    def _paint_campfire(self, painter: QPainter, cell: QRectF) -> None:
        """Paint one readable code-drawn campfire inside a world cell."""
        center = cell.center()
        center_y = center.y() + CELL_SIZE * 0.06
        painter.save()
        # Warm glow so the site is readable on every terrain palette.
        glow = QRadialGradient(QPointF(center.x(), center_y), CELL_SIZE * 0.62)
        glow.setColorAt(0.0, QColor(255, 176, 74, 96))
        glow.setColorAt(0.55, QColor(255, 120, 36, 30))
        glow.setColorAt(1.0, QColor(255, 90, 20, 0))
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QBrush(glow))
        painter.drawEllipse(
            QPointF(center.x(), center_y), CELL_SIZE * 0.62, CELL_SIZE * 0.62
        )
        # Scorched ground and a ring of small stones.
        painter.setBrush(QColor(30, 23, 17, 205))
        painter.drawEllipse(
            QPointF(center.x(), center_y), CELL_SIZE * 0.33, CELL_SIZE * 0.19
        )
        painter.setPen(QPen(QColor("#262820"), 1.0))
        painter.setBrush(QColor("#92978c"))
        for offset_x, offset_y, radius in (
            (-8.0, 4.5, 2.8),
            (-2.5, 6.5, 2.5),
            (4.0, 6.2, 2.7),
            (8.5, 3.5, 2.4),
            (7.0, -1.5, 2.2),
            (-7.5, -1.8, 2.3),
        ):
            painter.drawEllipse(
                QPointF(center.x() + offset_x, center_y + offset_y),
                radius,
                radius * 0.8,
            )
        # Two crossed logs.
        painter.setPen(
            QPen(
                QColor("#6b4427"),
                3.0,
                Qt.PenStyle.SolidLine,
                Qt.PenCapStyle.RoundCap,
            )
        )
        painter.drawLine(
            QPointF(center.x() - 6.5, center_y + 4.5),
            QPointF(center.x() + 6.5, center_y - 1.0),
        )
        painter.drawLine(
            QPointF(center.x() - 6.0, center_y - 0.5),
            QPointF(center.x() + 6.5, center_y + 4.8),
        )
        # Three stacked flame tongues.
        for width, height, lift, color in (
            (11.5, 20.0, 8.0, QColor("#e65f20")),
            (8.0, 14.8, 9.5, QColor("#ffad32")),
            (4.2, 8.6, 10.5, QColor("#fff1b0")),
        ):
            top = center_y + lift - height
            flame = QPainterPath()
            flame.moveTo(center.x(), top)
            flame.cubicTo(
                QPointF(center.x() + width * 0.85, top + height * 0.45),
                QPointF(center.x() + width * 0.68, center_y + lift - 1.0),
                QPointF(center.x(), center_y + lift),
            )
            flame.cubicTo(
                QPointF(center.x() - width * 0.68, center_y + lift - 1.0),
                QPointF(center.x() - width * 0.80, top + height * 0.45),
                QPointF(center.x(), top),
            )
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(color)
            painter.drawPath(flame)
        painter.restore()

    def _draw_birds(
        self,
        painter: QPainter,
        now: float,
        camera_x: float,
        camera_y: float,
        offset_x: int,
        offset_y: int,
        cols: int,
        rows: int,
    ) -> None:
        for _kind, creature, motion, center_x, center_y, _py, _px in (
            self._visible_creature_draws(
                ("bird",),
                now,
                camera_x,
                camera_y,
                offset_x,
                offset_y,
                cols,
                rows,
            )
        ):
            self._draw_bird(painter, center_x, center_y, creature, now, motion)

    def _draw_tree(
        self,
        painter: QPainter,
        cx: float,
        cy: float,
        entity: object,
        now: float,
    ) -> None:
        variant = int(getattr(entity, "variant", 0)) % 4
        phase = _stable_phase(_entity_identity(entity))
        sway = math.sin(now * 0.9 + phase) * 1.25 + math.sin(
            now * 1.7 + phase * 1.7
        ) * 0.4
        palettes = (
            ("#3b2a1c", "#1f4a31", "#2d6841", "#4f8c55", "#8abd6c"),
            ("#39281b", "#1c4436", "#295d47", "#3f7d5b", "#82b58a"),
            ("#44301f", "#5a4a1f", "#8a6a28", "#b08a3c", "#ddbd6c"),
            ("#3a2a1e", "#493a22", "#7d4b2a", "#a96a3b", "#d99c5c"),
        )
        trunk_color, dark, base, mid, light = palettes[variant]
        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(0, 0, 0, 88))
        painter.drawEllipse(QPointF(cx, cy + 11.0), 11.0, 3.3)

        painter.setBrush(QColor(trunk_color))
        trunk = QPainterPath()
        trunk.moveTo(cx - 2.7, cy + 10.6)
        trunk.lineTo(cx - 1.7, cy - 1.0)
        trunk.lineTo(cx + 1.7, cy - 1.0)
        trunk.lineTo(cx + 2.7, cy + 10.6)
        trunk.closeSubpath()
        painter.drawPath(trunk)
        painter.setBrush(QColor(trunk_color).darker(118))
        painter.drawEllipse(QPointF(cx - 2.3, cy + 10.0), 2.2, 0.95)
        painter.drawEllipse(QPointF(cx + 2.3, cy + 10.0), 2.2, 0.95)

        if variant in (1, 3):
            # Layered conifer canopy; higher tiers sway a little more.
            tiers = (
                (9.5, -18.0, 9.5, dark),
                (11.5, -12.0, 11.0, base),
                (13.0, -5.0, 11.5, mid),
            )
            for index, (half_width, top, height, color) in enumerate(tiers):
                offset = sway * (0.35 + 0.22 * index)
                path = QPainterPath()
                path.moveTo(cx + offset, cy + top)
                path.lineTo(cx - half_width + offset * 0.6, cy + top + height)
                path.lineTo(cx + half_width + offset * 0.6, cy + top + height)
                path.closeSubpath()
                painter.setBrush(QColor(color))
                painter.drawPath(path)
            painter.setBrush(QColor(light))
            painter.drawEllipse(
                QPointF(cx - 3.0 + sway * 0.5, cy - 10.5), 3.0, 1.8
            )
            painter.setBrush(QColor(light).darker(112))
            painter.drawEllipse(
                QPointF(cx + 3.6 + sway * 0.4, cy - 4.0), 3.4, 1.6
            )
        else:
            blobs = (
                (-5.2, -8.0, 7.2, 5.8, dark),
                (5.2, -8.0, 7.2, 5.8, dark),
                (0.0, -12.8, 8.4, 6.8, base),
                (-4.2, -13.6, 5.8, 4.6, mid),
                (4.4, -13.2, 5.4, 4.2, mid),
                (0.4, -17.0, 4.6, 3.4, light),
            )
            for dx, dy, rx, ry, color in blobs:
                painter.setBrush(QColor(color))
                painter.drawEllipse(
                    QPointF(cx + dx + sway * (0.35 - dy * 0.035), cy + dy), rx, ry
                )
            painter.setBrush(QColor(light))
            painter.drawEllipse(
                QPointF(cx - 3.0 + sway * 0.8, cy - 15.2), 2.2, 1.4
            )
            painter.setBrush(QColor(light).darker(110))
            painter.drawEllipse(
                QPointF(cx + 4.2 + sway * 0.6, cy - 8.4), 2.0, 1.2
            )
        painter.restore()

    def _draw_rock(
        self,
        painter: QPainter,
        cx: float,
        cy: float,
        entity: object,
        now: float,
    ) -> None:
        variant = int(getattr(entity, "variant", 0)) % 4
        palettes = (
            ("#252b2d", "#5a6263", "#7f8988", "#aab4af", "#cdd6cf"),
            ("#3f2f21", "#7d6248", "#a38360", "#c2a27a", "#e0c59d"),
            ("#27342a", "#4e5e4d", "#6d7d62", "#8d9b76", "#b7c397"),
            ("#282c37", "#535b69", "#747d8a", "#979fa9", "#c4cbd1"),
        )
        shadow, dark, mid, light, highlight = palettes[variant]
        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(0, 0, 0, 82))
        painter.drawEllipse(QPointF(cx, cy + 9.2), 11.2, 3.0)
        outline = QPen(
            QColor(dark),
            0.95,
            Qt.PenStyle.SolidLine,
            Qt.PenCapStyle.RoundCap,
            Qt.PenJoinStyle.RoundJoin,
        )
        if variant == 0:
            # Rounded boulder with a tiny companion stone.
            body = QPainterPath()
            body.moveTo(cx - 10.4, cy + 8.2)
            body.cubicTo(cx - 13.0, cy + 3.0, cx - 10.4, cy - 4.4, cx - 4.6, cy - 7.6)
            body.cubicTo(cx + 0.2, cy - 10.2, cx + 8.0, cy - 8.0, cx + 10.4, cy - 2.2)
            body.cubicTo(cx + 12.8, cy + 2.4, cx + 10.8, cy + 7.6, cx + 5.8, cy + 8.6)
            body.lineTo(cx - 5.2, cy + 8.6)
            body.closeSubpath()
            painter.setPen(outline)
            painter.setBrush(QColor(mid))
            painter.drawPath(body)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(light))
            facet = QPainterPath()
            facet.moveTo(cx - 7.4, cy + 1.0)
            facet.cubicTo(cx - 6.6, cy - 3.4, cx - 2.8, cy - 6.0, cx + 1.2, cy - 5.4)
            facet.cubicTo(cx + 2.8, cy - 2.2, cx + 0.8, cy + 1.0, cx - 2.4, cy + 2.6)
            facet.closeSubpath()
            painter.drawPath(facet)
            painter.setBrush(QColor(highlight))
            painter.drawEllipse(QPointF(cx - 2.2, cy - 4.4), 2.2, 1.0)
            painter.setPen(
                QPen(
                    QColor(shadow),
                    0.9,
                    Qt.PenStyle.SolidLine,
                    Qt.PenCapStyle.RoundCap,
                )
            )
            painter.drawLine(QPointF(cx + 1.8, cy + 1.8), QPointF(cx + 5.2, cy + 8.4))
            painter.setPen(outline)
            painter.setBrush(QColor(dark))
            painter.drawEllipse(QPointF(cx + 9.0, cy + 6.6), 3.2, 2.0)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(mid))
            painter.drawEllipse(QPointF(cx + 8.6, cy + 6.0), 2.5, 1.5)
        elif variant == 1:
            # Flat sandstone slab with a top face and horizontal strata.
            body = QPainterPath()
            body.moveTo(cx - 12.6, cy + 4.0)
            body.lineTo(cx - 10.4, cy - 1.6)
            body.lineTo(cx - 4.6, cy - 5.6)
            body.lineTo(cx + 4.4, cy - 6.4)
            body.lineTo(cx + 11.2, cy - 1.6)
            body.lineTo(cx + 12.8, cy + 4.0)
            body.lineTo(cx + 8.4, cy + 8.6)
            body.lineTo(cx - 8.0, cy + 8.6)
            body.closeSubpath()
            painter.setPen(outline)
            painter.setBrush(QColor(mid))
            painter.drawPath(body)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(light))
            top_face = QPainterPath()
            top_face.moveTo(cx - 9.4, cy - 1.2)
            top_face.lineTo(cx - 4.0, cy - 4.6)
            top_face.lineTo(cx + 5.0, cy - 4.9)
            top_face.lineTo(cx + 9.4, cy - 1.0)
            top_face.lineTo(cx + 4.0, cy + 1.6)
            top_face.lineTo(cx - 4.2, cy + 1.7)
            top_face.closeSubpath()
            painter.drawPath(top_face)
            painter.setBrush(QColor(highlight))
            painter.drawEllipse(QPointF(cx - 1.0, cy - 2.6), 3.4, 1.0)
            painter.setPen(
                QPen(
                    QColor(shadow),
                    1.0,
                    Qt.PenStyle.SolidLine,
                    Qt.PenCapStyle.RoundCap,
                )
            )
            painter.drawLine(QPointF(cx - 7.2, cy + 4.8), QPointF(cx + 5.4, cy + 4.9))
            painter.drawLine(QPointF(cx - 4.0, cy + 7.0), QPointF(cx + 8.2, cy + 7.1))
            painter.setPen(
                QPen(
                    QColor(dark),
                    0.9,
                    Qt.PenStyle.SolidLine,
                    Qt.PenCapStyle.RoundCap,
                )
            )
            painter.drawLine(QPointF(cx + 1.8, cy - 4.6), QPointF(cx + 3.8, cy - 1.2))
        elif variant == 2:
            # Moss-covered boulder.
            body = QPainterPath()
            body.moveTo(cx - 10.2, cy + 8.0)
            body.cubicTo(cx - 12.6, cy + 3.0, cx - 9.8, cy - 4.0, cx - 3.2, cy - 7.6)
            body.cubicTo(cx + 2.2, cy - 10.2, cx + 9.2, cy - 7.0, cx + 11.0, cy - 1.2)
            body.cubicTo(cx + 12.8, cy + 4.0, cx + 9.4, cy + 8.6, cx + 3.8, cy + 8.6)
            body.closeSubpath()
            painter.setPen(outline)
            painter.setBrush(QColor(mid))
            painter.drawPath(body)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(dark))
            painter.drawEllipse(QPointF(cx - 1.8, cy + 5.6), 6.0, 2.3)
            painter.setBrush(QColor(light))
            painter.drawEllipse(QPointF(cx + 2.8, cy - 1.2), 5.2, 3.6)
            painter.setBrush(QColor("#4c6e43"))
            painter.drawEllipse(QPointF(cx - 3.6, cy - 5.2), 4.2, 1.9)
            painter.drawEllipse(QPointF(cx + 2.6, cy - 6.2), 3.0, 1.4)
            painter.setBrush(QColor("#6f925d"))
            painter.drawEllipse(QPointF(cx - 4.6, cy - 5.6), 2.0, 0.9)
            painter.setBrush(QColor("#5d7e50"))
            painter.drawEllipse(QPointF(cx - 6.4, cy + 1.2), 1.5, 0.9)
            painter.drawEllipse(QPointF(cx + 6.0, cy + 2.6), 1.3, 0.8)
        else:
            # Tall split slate shards.
            left = QPainterPath()
            left.moveTo(cx - 10.2, cy + 8.4)
            left.lineTo(cx - 8.6, cy - 2.6)
            left.lineTo(cx - 5.0, cy - 8.4)
            left.lineTo(cx - 1.2, cy - 3.2)
            left.lineTo(cx - 2.4, cy + 8.4)
            left.closeSubpath()
            painter.setPen(outline)
            painter.setBrush(QColor(mid))
            painter.drawPath(left)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(light))
            painter.drawEllipse(QPointF(cx - 5.5, cy - 2.4), 1.7, 2.4)
            right = QPainterPath()
            right.moveTo(cx + 0.8, cy + 8.4)
            right.lineTo(cx + 2.8, cy - 5.8)
            right.lineTo(cx + 6.6, cy - 1.6)
            right.lineTo(cx + 9.8, cy + 3.4)
            right.lineTo(cx + 8.0, cy + 8.4)
            right.closeSubpath()
            painter.setPen(outline)
            painter.setBrush(QColor(light))
            painter.drawPath(right)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(highlight))
            painter.drawEllipse(QPointF(cx + 5.0, cy - 2.4), 1.4, 2.6)
            painter.setPen(
                QPen(
                    QColor(shadow),
                    0.9,
                    Qt.PenStyle.SolidLine,
                    Qt.PenCapStyle.RoundCap,
                )
            )
            painter.drawLine(QPointF(cx + 3.8, cy + 2.0), QPointF(cx + 7.0, cy + 7.4))
        painter.restore()

    def _draw_stump(
        self,
        painter: QPainter,
        cx: float,
        cy: float,
        entity: object,
        now: float,
    ) -> None:
        variant = int(getattr(entity, "variant", 0)) % 3
        palettes = (
            ("#3b2817", "#6f5033", "#8f6a43", "#c49b64", "#e0bd86"),
            ("#2c251f", "#554536", "#75624d", "#9c8768", "#c2ac87"),
            ("#22301d", "#46523a", "#5f6a48", "#8a9061", "#aab37f"),
        )
        shadow, dark, bark, rim, cut = palettes[variant]
        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(0, 0, 0, 80))
        painter.drawEllipse(QPointF(cx, cy + 9.3), 10.4, 2.9)
        half_top = (6.4, 7.0, 7.6)[variant]
        half_bottom = (7.8, 9.4, 9.0)[variant]
        top_y = (cy - 5.4, cy - 4.4, cy - 5.8)[variant]
        bottom_y = cy + 8.8
        painter.setBrush(QColor(dark))
        painter.drawEllipse(QPointF(cx - half_bottom * 0.78, cy + 7.6), 3.0, 1.5)
        painter.drawEllipse(QPointF(cx + half_bottom * 0.78, cy + 7.8), 2.8, 1.4)
        body = QPainterPath()
        body.moveTo(cx - half_bottom, bottom_y)
        body.cubicTo(
            cx - half_bottom * 0.92,
            cy + 2.4,
            cx - half_top,
            top_y + 2.4,
            cx - half_top,
            top_y,
        )
        body.lineTo(cx + half_top, top_y)
        body.cubicTo(
            cx + half_top,
            top_y + 2.4,
            cx + half_bottom * 0.92,
            cy + 2.4,
            cx + half_bottom,
            bottom_y,
        )
        body.quadTo(cx, bottom_y + 2.2, cx - half_bottom, bottom_y)
        body.closeSubpath()
        painter.setPen(
            QPen(
                QColor(shadow),
                1.0,
                Qt.PenStyle.SolidLine,
                Qt.PenCapStyle.RoundCap,
                Qt.PenJoinStyle.RoundJoin,
            )
        )
        painter.setBrush(QColor(bark))
        painter.drawPath(body)

        painter.setPen(
            QPen(
                QColor(shadow),
                1.0,
                Qt.PenStyle.SolidLine,
                Qt.PenCapStyle.RoundCap,
            )
        )
        painter.drawLine(
            QPointF(cx - half_top * 0.48, top_y + 3.6),
            QPointF(cx - half_bottom * 0.40, bottom_y - 1.0),
        )
        painter.drawLine(
            QPointF(cx + half_top * 0.34, top_y + 4.0),
            QPointF(cx + half_bottom * 0.36, bottom_y - 2.2),
        )
        painter.setPen(
            QPen(
                QColor(rim),
                0.9,
                Qt.PenStyle.SolidLine,
                Qt.PenCapStyle.RoundCap,
            )
        )
        painter.drawLine(
            QPointF(cx + half_top * 0.48, top_y + 4.8),
            QPointF(cx + half_bottom * 0.55, bottom_y - 2.8),
        )

        painter.setPen(QPen(QColor(shadow), 0.9))
        painter.setBrush(QColor(cut))
        painter.drawEllipse(QPointF(cx, top_y), half_top, 2.6)
        painter.setPen(QPen(QColor(rim), 0.8))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawEllipse(QPointF(cx, top_y), half_top * 0.68, 1.75)
        painter.drawEllipse(QPointF(cx, top_y), half_top * 0.34, 0.88)

        if variant == 0:
            # Freshly cut stump with a short side branch.
            painter.setPen(QPen(QColor(dark), 1.0, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
            painter.setBrush(QColor(bark))
            painter.drawEllipse(QPointF(cx + half_top + 1.9, cy + 1.5), 2.0, 2.6)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(rim))
            painter.drawEllipse(QPointF(cx + half_top + 2.0, cy + 0.9), 1.2, 1.4)
        elif variant == 1:
            # Weathered, wider stump with cracks and a broken rim notch.
            painter.setPen(
                QPen(
                    QColor(shadow),
                    1.0,
                    Qt.PenStyle.SolidLine,
                    Qt.PenCapStyle.RoundCap,
                )
            )
            painter.drawLine(
                QPointF(cx - half_top * 0.10, top_y - 2.3),
                QPointF(cx + half_top * 0.24, top_y + 1.8),
            )
            painter.drawLine(
                QPointF(cx - half_bottom * 0.20, cy + 2.0),
                QPointF(cx - half_bottom * 0.05, cy + 6.6),
            )
            notch = QPainterPath()
            notch.moveTo(cx + half_top * 0.15, top_y - 2.4)
            notch.lineTo(cx + half_top * 0.55, top_y - 1.2)
            notch.lineTo(cx + half_top * 0.30, top_y + 0.6)
            notch.closeSubpath()
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(shadow))
            painter.drawPath(notch)
        else:
            # Old mossy stump.
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor("#4f6d3d"))
            painter.drawEllipse(
                QPointF(cx - half_top * 0.40, top_y + 0.6),
                half_top * 0.48,
                1.45,
            )
            painter.drawEllipse(QPointF(cx + half_bottom * 0.62, cy + 4.6), 2.4, 3.0)
            painter.setBrush(QColor("#6d8c51"))
            painter.drawEllipse(
                QPointF(cx - half_top * 0.55, top_y - 0.2),
                half_top * 0.20,
                0.65,
            )
            painter.drawEllipse(QPointF(cx + half_bottom * 0.58, cy + 3.8), 1.2, 1.5)
        painter.restore()

    def _draw_raspberry_bush(
        self,
        painter: QPainter,
        cx: float,
        cy: float,
        entity: object,
        now: float,
    ) -> None:
        variant = int(getattr(entity, "variant", 0)) % 3
        mature = bool(getattr(entity, "mature", True))
        phase = _stable_phase(_entity_identity(entity))
        sway = math.sin(now * 1.6 + phase) * 0.9
        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(0, 0, 0, 74))
        painter.drawEllipse(QPointF(cx, cy + 9.4), 9.4, 2.8)
        painter.setBrush(QColor("#5a432b"))
        painter.drawRoundedRect(QRectF(cx - 1.0, cy + 3.0, 2.0, 6.2), 0.9, 0.9)
        palette = (
            ("#2e5d35", "#3f7a42", "#5b9856"),
            ("#2c5b3b", "#3c7648", "#5a9160"),
            ("#356031", "#487d3d", "#679a55"),
        )
        if not mature:
            palette = (
                ("#40564a", "#516a58", "#697e6e"),
                ("#3e544b", "#4d6558", "#687c71"),
                ("#47584a", "#586b58", "#6e7f6e"),
            )
        colors = palette[variant]
        blobs = (
            (-5.0, 0.0, 5.4, 4.1),
            (4.8, 0.2, 5.4, 4.0),
            (0.0, -4.0, 6.0, 4.6),
            (-2.8, 2.2, 4.4, 3.0),
            (3.2, 2.4, 4.4, 3.0),
        )
        for index, (dx, dy, rx, ry) in enumerate(blobs):
            bob = math.sin(now * 1.4 + phase + index * 0.8) * 0.4
            painter.setBrush(QColor(colors[index % len(colors)]))
            painter.drawEllipse(
                QPointF(cx + dx + sway * (0.55 + index * 0.12), cy + dy + bob),
                rx,
                ry,
            )
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.setPen(
            QPen(
                QColor("#4d3823"),
                0.9,
                Qt.PenStyle.SolidLine,
                Qt.PenCapStyle.RoundCap,
            )
        )
        for index, (dx, dy, tx, ty) in enumerate(
            ((-5.5, 3.2, -6.6, -1.4), (5.2, 3.4, 6.6, -1.0), (0.0, 2.8, 0.4, -5.0))
        ):
            painter.drawLine(
                QPointF(cx + dx, cy + dy),
                QPointF(
                    cx + tx + sway * 0.6,
                    cy + ty + math.sin(now * 1.4 + phase + index) * 0.3,
                ),
            )
        berry_offsets = (
            (-6.0, -1.0),
            (4.8, -2.2),
            (-2.2, -5.0),
            (1.6, -6.0),
            (-4.0, 2.6),
            (4.0, 2.8),
            (0.4, -0.4),
            (6.2, 0.8),
            (-7.0, 2.0),
        )
        if mature:
            painter.setPen(Qt.PenStyle.NoPen)
            for index, (dx, dy) in enumerate(berry_offsets):
                if (index + variant) % 9 == 8:
                    continue
                bob = math.sin(now * 2.0 + phase + index * 0.7) * 0.32
                berry_x = cx + dx + sway * 0.7
                berry_y = cy + dy + bob
                painter.setBrush(QColor("#8f1d2c"))
                painter.drawEllipse(QPointF(berry_x, berry_y), 2.0, 2.0)
                painter.setBrush(QColor("#d43b4a"))
                painter.drawEllipse(QPointF(berry_x, berry_y), 1.55, 1.55)
                painter.setBrush(QColor(255, 220, 214, 190))
                painter.drawEllipse(
                    QPointF(berry_x - 0.55, berry_y - 0.6), 0.45, 0.4
                )
        else:
            painter.setPen(Qt.PenStyle.NoPen)
            for index, (dx, dy) in enumerate(berry_offsets[:3]):
                painter.setBrush(QColor("#7d9872"))
                painter.drawEllipse(
                    QPointF(cx + dx + sway * 0.5, cy + dy), 1.0, 1.0
                )
            painter.setBrush(QColor("#8a6a4a"))
            for index in range(3):
                painter.drawEllipse(
                    QPointF(
                        cx + (-3.5 + index * 3.4) + sway * 0.5,
                        cy + (-2.6 - index * 0.8),
                    ),
                    0.75,
                    0.75,
                )
        painter.restore()

    def _draw_rabbit(
        self,
        painter: QPainter,
        cx: float,
        cy: float,
        creature: object,
        now: float,
        motion: _ActorMotion | None,
    ) -> None:
        variant = int(getattr(creature, "variant", 0)) % 3
        facing = str(getattr(creature, "facing", "south"))
        flip = -1.0 if facing == "west" else 1.0
        phase = _stable_phase(_creature_identity(creature))
        progress = _motion_progress(motion, now)
        moving = 0.0 < progress < 1.0
        hop = math.sin(math.pi * progress) * 8.0 if moving else 0.0
        body_palette = (
            ("#f3f0e7", "#cfc7b7"),
            ("#c8b69b", "#a38e73"),
            ("#d9ba8c", "#b59464"),
        )
        body_color, shade = body_palette[variant]
        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(0, 0, 0, max(40, 92 - int(hop * 5))))
        painter.drawEllipse(
            QPointF(cx, cy + 9.8), max(3.6, 7.4 - hop * 0.2), 2.5
        )
        painter.translate(cx, cy - hop)
        painter.scale(flip, 1.0)

        foot_swing = math.sin(now * 9.0 + phase) * 1.5 if moving else 0.0
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(shade))
        painter.drawEllipse(QPointF(-4.5 + foot_swing, 7.2), 3.0, 1.4)
        painter.drawEllipse(QPointF(4.6 - foot_swing, 7.2), 3.0, 1.4)

        painter.setBrush(QColor("#fbf8f1"))
        painter.drawEllipse(QPointF(-7.8, 1.0), 2.4, 2.4)

        body_gradient = QLinearGradient(QPointF(0, -5), QPointF(0, 8))
        body_gradient.setColorAt(0.0, QColor(body_color).lighter(106))
        body_gradient.setColorAt(1.0, QColor(shade))
        painter.setBrush(QBrush(body_gradient))
        painter.setPen(QPen(QColor("#6f5d4a"), 0.9))
        painter.drawEllipse(QPointF(0.0, 1.8), 7.0, 5.4)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor("#fffaf0"))
        painter.drawEllipse(QPointF(1.2, 4.0), 4.2, 2.8)

        ear_angle = math.sin(now * 5.0 + phase) * 4.0 if moving else math.sin(
            now * 1.3 + phase
        ) * 1.4
        for ear_x, ear_y, ear_rotation, inner_alpha in (
            (4.4, -7.4, -16.0 - ear_angle, 235),
            (7.0, -7.2, 4.0 - ear_angle * 0.65, 210),
        ):
            painter.save()
            painter.translate(ear_x, ear_y)
            painter.rotate(ear_rotation)
            painter.setPen(QPen(QColor("#6f5d4a"), 0.7))
            painter.setBrush(QColor(body_color))
            painter.drawEllipse(QPointF(0.0, -3.6), 1.75, 4.5)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(241, 167, 160, inner_alpha))
            painter.drawEllipse(QPointF(0.0, -3.5), 0.85, 3.1)
            painter.restore()

        painter.setPen(QPen(QColor("#6f5d4a"), 0.8))
        painter.setBrush(QColor(body_color))
        painter.drawEllipse(QPointF(5.8, -4.4), 4.3, 4.0)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor("#2b2118"))
        painter.drawEllipse(QPointF(7.4, -4.6), 0.95, 1.1)
        painter.setBrush(QColor(255, 255, 255, 205))
        painter.drawEllipse(QPointF(7.7, -4.95), 0.28, 0.35)
        painter.setBrush(QColor("#e08f8a"))
        painter.drawEllipse(QPointF(9.6, -3.3), 0.75, 0.65)
        painter.setPen(
            QPen(
                QColor(120, 104, 88, 150),
                0.55,
                Qt.PenStyle.SolidLine,
                Qt.PenCapStyle.RoundCap,
            )
        )
        painter.drawLine(QPointF(9.6, -3.0), QPointF(12.4, -3.4))
        painter.drawLine(QPointF(9.5, -2.7), QPointF(12.0, -1.9))
        painter.restore()

    def _draw_fox(
        self,
        painter: QPainter,
        cx: float,
        cy: float,
        creature: object,
        now: float,
        motion: _ActorMotion | None,
    ) -> None:
        variant = int(getattr(creature, "variant", 0)) % 2
        facing = str(getattr(creature, "facing", "south"))
        flip = -1.0 if facing == "west" else 1.0
        phase = _stable_phase(_creature_identity(creature))
        progress = _motion_progress(motion, now)
        moving = 0.0 < progress < 1.0
        palettes = (
            ("#d97932", "#a8541f", "#f6dcc0", "#f7f1e6"),
            ("#9a857a", "#6f5d55", "#ead9c8", "#f5f0e8"),
        )
        body_color, dark, belly, tail_tip = palettes[variant]
        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(0, 0, 0, 86))
        painter.drawEllipse(QPointF(cx, cy + 10.2), 10.4, 3.0)
        bob = math.sin(now * 10.0 + phase) * 0.7 if moving else 0.0
        painter.translate(cx, cy + bob)
        painter.scale(flip, 1.0)

        leg_swing = math.sin(now * 12.0 + phase) * 2.0 if moving else 0.0
        painter.setBrush(QColor(dark))
        for leg_x, swing in (
            (-5.0, leg_swing),
            (-1.7, -leg_swing),
            (3.0, -leg_swing),
            (5.7, leg_swing),
        ):
            painter.drawRoundedRect(
                QRectF(leg_x - 1.25 + swing, 5.2, 2.5, 5.6), 1.1, 1.1
            )

        tail_sway = math.sin(now * 2.2 + phase) * 1.6 + (
            math.sin(now * 10.0 + phase) * 1.2 if moving else 0.0
        )
        tail = QPainterPath(QPointF(-5.2, 2.2))
        tail.cubicTo(
            QPointF(-9.0, -1.0),
            QPointF(-12.0 + tail_sway * 0.3, -3.8),
            QPointF(-15.0 + tail_sway, 0.6),
        )
        tail.cubicTo(
            QPointF(-13.4 + tail_sway, 4.0),
            QPointF(-9.2, 4.4),
            QPointF(-5.2, 4.0),
        )
        tail.closeSubpath()
        painter.setPen(QPen(QColor(dark), 0.7))
        painter.setBrush(QColor(body_color))
        painter.drawPath(tail)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(tail_tip))
        painter.drawEllipse(QPointF(-13.6 + tail_sway, 1.4), 2.1, 2.6)

        body_gradient = QLinearGradient(QPointF(0, -4), QPointF(0, 8))
        body_gradient.setColorAt(0.0, QColor(body_color).lighter(108))
        body_gradient.setColorAt(1.0, QColor(dark))
        painter.setBrush(QBrush(body_gradient))
        painter.setPen(QPen(QColor("#5e3a20"), 0.8))
        painter.drawEllipse(QPointF(0.0, 2.0), 8.2, 5.0)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(belly))
        painter.drawEllipse(QPointF(1.6, 4.2), 4.8, 2.5)

        for ear_x, ear_rotation in ((5.0, -22.0), (8.0, -10.0)):
            painter.save()
            painter.translate(ear_x, -6.4)
            painter.rotate(ear_rotation)
            ear = QPainterPath(QPointF(0.0, -4.6))
            ear.lineTo(QPointF(2.2, 1.0))
            ear.lineTo(QPointF(-2.2, 1.0))
            ear.closeSubpath()
            painter.setBrush(QColor(body_color))
            painter.setPen(QPen(QColor("#5e3a20"), 0.7))
            painter.drawPath(ear)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor("#3c2a21"))
            ear_inner = QPainterPath(QPointF(0.0, -3.0))
            ear_inner.lineTo(QPointF(1.1, 0.5))
            ear_inner.lineTo(QPointF(-1.1, 0.5))
            ear_inner.closeSubpath()
            painter.drawPath(ear_inner)
            painter.restore()

        painter.setPen(QPen(QColor("#5e3a20"), 0.8))
        painter.setBrush(QColor(body_color))
        painter.drawEllipse(QPointF(7.0, -3.2), 4.4, 3.8)
        snout = QPainterPath(QPointF(9.4, -4.2))
        snout.lineTo(QPointF(12.8, -2.4))
        snout.lineTo(QPointF(9.2, -0.8))
        snout.closeSubpath()
        painter.setBrush(QColor(body_color))
        painter.drawPath(snout)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(belly))
        painter.drawEllipse(QPointF(8.6, -1.4), 2.2, 1.5)
        painter.setBrush(QColor("#2b2118"))
        painter.drawEllipse(QPointF(9.0, -4.0), 0.9, 1.0)
        painter.setBrush(QColor(255, 255, 255, 190))
        painter.drawEllipse(QPointF(9.25, -4.3), 0.26, 0.32)
        painter.setBrush(QColor("#2b2118"))
        painter.drawEllipse(QPointF(12.5, -2.5), 0.75, 0.62)
        painter.restore()

    def _draw_bird(
        self,
        painter: QPainter,
        cx: float,
        cy: float,
        creature: object,
        now: float,
        motion: _ActorMotion | None,
    ) -> None:
        variant = int(getattr(creature, "variant", 0)) % 3
        facing = str(getattr(creature, "facing", "south"))
        flip = -1.0 if facing == "west" else 1.0
        phase = _stable_phase(_creature_identity(creature))
        progress = _motion_progress(motion, now)
        moving = 0.0 < progress < 1.0
        palettes = (
            ("#9a7b55", "#6e5236", "#e6d1ae", "#e0a63c"),
            ("#4f86ad", "#33607d", "#e8edf0", "#e8a63a"),
            ("#c9472f", "#8f2c1f", "#f4e2c8", "#e7a03a"),
        )
        body_color, wing_color, belly_color, beak_color = palettes[variant]
        bob = math.sin(now * 2.6 + phase) * 1.3
        flap = math.sin(now * (13.0 if moving else 9.0) + phase)
        wing_lift = flap * 3.4
        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(0, 0, 0, 52))
        painter.drawEllipse(QPointF(cx, cy + 11.4), 6.2, 1.9)
        painter.translate(cx, cy - 7.6 + bob)
        painter.scale(flip, 1.0)

        painter.setBrush(QColor(wing_color))
        tail = QPainterPath(QPointF(-4.8, 0.4))
        tail.lineTo(QPointF(-11.0, -1.8))
        tail.lineTo(QPointF(-10.2, 2.4))
        tail.closeSubpath()
        painter.drawPath(tail)

        painter.save()
        painter.translate(-0.6, -0.8)
        painter.rotate(-28.0 - flap * 24.0)
        far_wing = QPainterPath(QPointF(0.0, 0.0))
        far_wing.cubicTo(
            QPointF(-3.0, -3.0), QPointF(-7.0, -1.5), QPointF(-8.4, 1.0)
        )
        far_wing.cubicTo(
            QPointF(-5.2, 1.2), QPointF(-2.2, 1.6), QPointF(0.0, 0.0)
        )
        far_wing.closeSubpath()
        painter.setBrush(QColor(wing_color).darker(112))
        painter.drawPath(far_wing)
        painter.restore()

        body_gradient = QLinearGradient(QPointF(0, -4), QPointF(0, 5))
        body_gradient.setColorAt(0.0, QColor(body_color).lighter(108))
        body_gradient.setColorAt(1.0, QColor(body_color).darker(108))
        painter.setBrush(QBrush(body_gradient))
        painter.setPen(QPen(QColor("#3a3028"), 0.7))
        painter.drawEllipse(QPointF(0.0, 0.6), 6.1, 3.7)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(belly_color))
        painter.drawEllipse(QPointF(1.2, 2.0), 3.9, 2.1)

        painter.save()
        painter.translate(0.4, -0.7)
        painter.rotate(16.0 + flap * 30.0)
        near_wing = QPainterPath(QPointF(0.0, 0.0))
        near_wing.cubicTo(
            QPointF(1.6, -3.6), QPointF(6.2, -2.6), QPointF(8.0 + wing_lift * 0.2, 0.6)
        )
        near_wing.cubicTo(
            QPointF(5.4, 2.2), QPointF(2.0, 2.0), QPointF(0.0, 0.0)
        )
        near_wing.closeSubpath()
        painter.setBrush(QColor(wing_color))
        painter.drawPath(near_wing)
        painter.setBrush(QColor(wing_color).lighter(118))
        painter.drawEllipse(QPointF(4.0, -0.8), 2.4, 0.9)
        painter.restore()

        painter.setPen(QPen(QColor("#3a3028"), 0.7))
        painter.setBrush(QColor(body_color))
        painter.drawEllipse(QPointF(5.0, -1.3), 2.8, 2.6)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(beak_color))
        beak = QPainterPath(QPointF(7.4, -1.8))
        beak.lineTo(QPointF(10.6, -0.8))
        beak.lineTo(QPointF(7.4, 0.2))
        beak.closeSubpath()
        painter.drawPath(beak)
        painter.setBrush(QColor("#1f1a15"))
        painter.drawEllipse(QPointF(6.0, -1.6), 0.72, 0.8)
        painter.setBrush(QColor(255, 255, 255, 200))
        painter.drawEllipse(QPointF(6.2, -1.85), 0.22, 0.26)
        painter.restore()

    def paintEvent(self, event) -> None:  # noqa: N802 - Qt API name
        now = time.monotonic()
        self._sync_motion_targets(now)
        self._sync_creature_motions(now)
        motion_active = self._motion_active(now)
        if motion_active:
            if not self._motion_timer.isActive():
                self._motion_timer.start()
        elif self._motion_timer.isActive():
            self._motion_timer.stop()
        has_ambient = bool(
            getattr(self.world, "entities", ())
            or getattr(self.world, "creatures", ())
        )
        if has_ambient and self.isVisible():
            if not self._ambient_timer.isActive():
                self._ambient_timer.start()
        elif self._ambient_timer.isActive():
            self._ambient_timer.stop()

        painter = QPainter(self)
        painter.fillRect(self.rect(), CANVAS_BACKGROUND)
        cols, rows, offset_x, offset_y = self.grid_metrics()
        grid_rect = QRectF(offset_x, offset_y, cols * CELL_SIZE, rows * CELL_SIZE)

        self_actor = self.world.self_actor
        self_motion = self._motions.get(self._self_id) if self._self_id is not None else None
        if self_motion is None and self_actor is not None:
            self_motion = _ActorMotion(self_actor.x, self_actor.y, now)
            if self._self_id is not None:
                self._motions[self._self_id] = self_motion
        if self_motion is None:
            self_motion = _ActorMotion(0, 0, now)
        self_x, self_y = self_motion.position(now)
        camera_x = self_x - cols // 2
        camera_y = self_y - rows // 2
        base_x = math.floor(camera_x)
        base_y = math.floor(camera_y)
        frac_x = camera_x - base_x
        frac_y = camera_y - base_y
        extra_col = 1 if frac_x > 1e-9 else 0
        extra_row = 1 if frac_y > 1e-9 else 0
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)

        target = QRectF(0, 0, CELL_SIZE, CELL_SIZE)
        painter.save()
        painter.setClipRect(grid_rect)
        for row in range(rows + extra_row):
            world_y = base_y + row
            top = offset_y + (row - frac_y) * CELL_SIZE
            for col in range(cols + extra_col):
                world_x = base_x + col
                code = self.world.tile_code(world_x, world_y)
                pixmap = self._tile_pixmaps.get(code, self._tile_pixmaps[0])
                target.moveTo(offset_x + (col - frac_x) * CELL_SIZE, top)
                painter.drawPixmap(target, pixmap, QRectF(0, 0, pixmap.width(), pixmap.height()))
        painter.restore()
        # Ruin/structure blocks belong to the terrain layer: after the ground
        # tiles and before the vignette, scenery, creatures and actors.
        self._draw_structures(
            painter, camera_x, camera_y, offset_x, offset_y, cols, rows
        )

        player_screen_x, player_screen_y = cols // 2, rows // 2
        player_center_x = offset_x + (player_screen_x + 0.5) * CELL_SIZE
        player_center_y = offset_y + (player_screen_y + 0.5) * CELL_SIZE

        vignette = QRadialGradient(
            QPointF(player_center_x, player_center_y),
            max(self.width(), self.height()) * 0.66,
        )
        vignette.setColorAt(0.0, QColor(0, 0, 0, 0))
        vignette.setColorAt(0.55, QColor(0, 0, 0, 0))
        vignette.setColorAt(1.0, QColor(0, 0, 0, 72))
        painter.fillRect(self.rect(), QBrush(vignette))
        warm = QRadialGradient(QPointF(player_center_x, player_center_y), 160)
        warm.setColorAt(0.0, QColor(255, 212, 120, 24))
        warm.setColorAt(0.6, QColor(255, 212, 120, 8))
        warm.setColorAt(1.0, QColor(255, 212, 120, 0))
        painter.fillRect(self.rect(), QBrush(warm))

        if self.show_chunk_borders:
            painter.save()
            painter.setClipRect(grid_rect)
            painter.setPen(QPen(CHUNK_LINE_COLOR, 1.0, Qt.PenStyle.SolidLine))
            for world_x in range(base_x, base_x + cols + 2):
                if world_x % CHUNK_SIZE == 0:
                    x = offset_x + (world_x - camera_x) * CELL_SIZE
                    painter.drawLine(QPointF(x, offset_y), QPointF(x, offset_y + rows * CELL_SIZE))
            for world_y in range(base_y, base_y + rows + 2):
                if world_y % CHUNK_SIZE == 0:
                    y = offset_y + (world_y - camera_y) * CELL_SIZE
                    painter.drawLine(QPointF(offset_x, y), QPointF(offset_x + cols * CELL_SIZE, y))
            self._draw_chunk_labels(painter, camera_x, camera_y, cols, rows, offset_x, offset_y)
            painter.restore()

        # Layering: terrain < rocks/stumps < bushes < trees < ground creatures < actors < birds.
        self._draw_scenery(
            painter, now, camera_x, camera_y, offset_x, offset_y, cols, rows
        )
        self._draw_ground_creatures(
            painter, now, camera_x, camera_y, offset_x, offset_y, cols, rows
        )
        # Campfires sit above the terrain/scenery/ground creatures and below
        # every actor (the player and other actors are drawn next).
        self._draw_campfires(
            painter, camera_x, camera_y, offset_x, offset_y, cols, rows
        )

        self_walk_phase = self_motion.walk_phase(now)
        others = [
            actor for actor in self.world.actors
            if actor.actor_id != self._self_id
        ]
        others.sort(key=lambda actor: (actor.y, actor.x, actor.name))
        for actor in others:
            motion = self._motions.get(actor.actor_id)
            if motion is None:
                continue
            actor_x, actor_y = motion.position(now)
            self._draw_other_actor_ui(
                painter,
                actor,
                cols,
                rows,
                offset_x,
                offset_y,
                grid_rect,
                player_screen_x,
                player_screen_y,
                camera_x,
                camera_y,
                actor_x,
                actor_y,
                motion.walk_phase(now),
                motion.walk_amount(now),
                (motion.direction_x, motion.direction_y),
            )
        if self_actor is not None and getattr(self_actor, "kind", "") == "human":
            self._draw_player(
                painter,
                player_center_x,
                player_center_y,
                walk_phase=self_walk_phase,
                walk_amount=self_motion.walk_amount(now),
                walk_direction=(self_motion.direction_x, self_motion.direction_y),
            )
        else:
            self._draw_ai_token(
                painter,
                player_center_x,
                player_center_y,
                walk_phase=self_walk_phase,
                walk_amount=self_motion.walk_amount(now),
            )
        self._draw_birds(
            painter, now, camera_x, camera_y, offset_x, offset_y, cols, rows
        )
        # Local solar night tint goes over terrain/scenery/actors/labels. The
        # gradient resamples the view's epoch at every visible world column,
        # so east and west can sit at different local phases.
        solar = self._solar_clock.now(getattr(self.world, "solar", None))
        gradient = solar_tint_gradient(
            solar,
            camera_x,
            camera_x + cols,
            offset_x,
            offset_x + cols * CELL_SIZE,
        )
        if gradient is not None:
            painter.save()
            painter.setClipRect(grid_rect)
            painter.fillRect(grid_rect, QBrush(gradient))
            painter.restore()
        painter.end()


class ChatLineEdit(QLineEdit):
    """Single-line chat composer with explicit Escape and focus-loss signals."""

    escapePressed = Signal()
    focusLost = Signal()

    def keyPressEvent(self, event) -> None:  # noqa: N802 - Qt API name
        if event.key() == Qt.Key.Key_Escape:
            event.accept()
            self.escapePressed.emit()
            return
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            # Let QLineEdit emit returnPressed, then keep the same event from
            # bubbling to the canvas' Enter fallback after the canvas regains
            # focus inside the send handler.
            super().keyPressEvent(event)
            event.accept()
            return
        super().keyPressEvent(event)

    def focusOutEvent(self, event) -> None:  # noqa: N802 - Qt API name
        super().focusOutEvent(event)
        self.focusLost.emit()


def _chat_field(message: object, name: str, default=None):
    """Read a chat field from either the parsed object or a raw mapping."""
    if isinstance(message, dict):
        keys = ("actorId", "actor_id") if name == "actor_id" else (name,)
        for key in keys:
            if key in message:
                return message[key]
        return default
    return getattr(message, name, default)


class EcologyDebugPanel(QFrame):
    """Compact read-only ecology diagnostics overlay, hidden until F3."""

    REFRESH_INTERVAL_MS = 1000
    RESULT_POLL_MS = 40

    def __init__(
        self,
        parent: QWidget | None = None,
        *,
        fetch=None,
        refresh_interval_ms: int = REFRESH_INTERVAL_MS,
    ) -> None:
        super().__init__(parent)
        self.setObjectName("ecologyDebugPanel")
        self.setFrameShape(QFrame.Shape.NoFrame)
        self.setFixedWidth(390)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self._fetch = fetch
        self._refresh_interval_ms = max(50, int(refresh_interval_ms))
        self.summary: dict | None = None
        self._generation = 0
        self._fetch_in_flight = False
        self._results: queue.Queue = queue.Queue()
        layout = QVBoxLayout(self)
        layout.setContentsMargins(10, 8, 10, 10)
        layout.setSpacing(4)
        header = QHBoxLayout()
        header.setContentsMargins(0, 0, 0, 0)
        title = QLabel("生态调试 · 只读", self)
        title.setObjectName("ecologyDebugTitle")
        title.setTextFormat(Qt.TextFormat.PlainText)
        header.addWidget(title)
        header.addStretch(1)
        hint = QLabel("F3 关闭", self)
        hint.setObjectName("ecologyDebugHint")
        hint.setTextFormat(Qt.TextFormat.PlainText)
        header.addWidget(hint)
        layout.addLayout(header)
        self.body_label = QLabel("按 F3 获取生态摘要", self)
        self.body_label.setObjectName("ecologyDebugBody")
        self.body_label.setTextFormat(Qt.TextFormat.PlainText)
        self.body_label.setWordWrap(True)
        layout.addWidget(self.body_label)
        self.status_label = QLabel("尚未刷新", self)
        self.status_label.setObjectName("ecologyDebugStatus")
        self.status_label.setTextFormat(Qt.TextFormat.PlainText)
        self.status_label.setWordWrap(True)
        layout.addWidget(self.status_label)
        self._result_timer = QTimer(self)
        self._result_timer.setInterval(self.RESULT_POLL_MS)
        self._result_timer.timeout.connect(self._drain_results)
        self._refresh_timer = QTimer(self)
        self._refresh_timer.setInterval(self._refresh_interval_ms)
        self._refresh_timer.timeout.connect(self.refresh)
        self.hide()

    def start(self) -> None:
        if not self.isVisible():
            self.show()
        self.raise_()
        self._result_timer.start()
        self._refresh_timer.start()
        self.refresh()

    def stop(self) -> None:
        self._refresh_timer.stop()
        self._result_timer.stop()
        self._generation += 1
        self._fetch_in_flight = False
        self.hide()

    def refresh(self) -> bool:
        if not self.isVisible() or self._fetch_in_flight:
            return False
        fetch = self._fetch
        if not callable(fetch):
            self._show_error("当前客户端不支持生态调试")
            return False
        self._fetch_in_flight = True
        generation = self._generation
        self.status_label.setStyleSheet("color: #cfe3d5;")
        if self.summary is None:
            self.status_label.setText("正在获取生态摘要…")
        else:
            self.status_label.setText("正在刷新生态摘要…")

        def run() -> None:
            try:
                summary = fetch()
            except Exception as error:  # noqa: BLE001 - delivered to the UI thread
                self._results.put((generation, None, error))
            else:
                self._results.put((generation, summary, None))

        threading.Thread(
            target=run,
            name="adventure-ecology-debug",
            daemon=True,
        ).start()
        return True

    def _drain_results(self) -> None:
        while True:
            try:
                generation, summary, error = self._results.get_nowait()
            except queue.Empty:
                return
            if generation != self._generation or not self.isVisible():
                continue
            self._fetch_in_flight = False
            if error is not None:
                self._show_error(error)
                continue
            try:
                self._apply_summary(summary)
            except Exception as error:  # noqa: BLE001 - malformed server payload
                self._show_error(error)

    def _show_error(self, error: object) -> None:
        message = str(error) or type(error).__name__
        self.status_label.setStyleSheet("color: #ffb38a;")
        self.status_label.setText(f"生态调试获取失败：{message}")

    def _apply_summary(self, summary: object) -> None:
        if not isinstance(summary, dict):
            raise ValueError("生态摘要格式无效")
        self.summary = dict(summary)
        values = self.summary

        def value(key: str) -> object:
            return values.get(key, "?")

        self.body_label.setText(
            f"version {value('version')}   ·   macroRegions {value('macroRegions')}\n"
            f"knownLocalRegions {value('knownLocalRegions')}   ·   "
            f"activeLocalRegions {value('activeLocalRegions')}   ·   "
            f"inactiveLocalRegions {value('inactiveLocalRegions')}\n"
            f"offlinePendingRegions {value('offlinePendingRegions')}   ·   "
            f"offlineCatchups {value('offlineCatchups')}   ·   "
            f"offlineAgentSteps {value('offlineAgentSteps')}\n"
            f"offlineBirths {value('offlineBirths')}   ·   "
            f"offlineDeaths {value('offlineDeaths')}   ·   "
            f"offlinePredationKills {value('offlinePredationKills')}\n"
            f"interestRecords {value('interestRecords')}   ·   "
            f"interestSequence {value('interestSequence')}   ·   "
            f"interestEvictions {value('interestEvictions')}\n"
            f"predatorMigrations {value('predatorMigrations')}   ·   "
            f"migrationCooldowns {value('migrationCooldowns')}"
        )
        self.status_label.setStyleSheet("color: #a9e6bf;")
        self.status_label.setText(
            f"已更新 {time.strftime('%H:%M:%S')} · 每 "
            f"{self._refresh_interval_ms / 1000:g} 秒刷新（仅打开时）"
        )


class MainWindow(QMainWindow):
    connectionLost = Signal(str)
    accountLoggedOut = Signal()

    def __init__(
        self,
        world: RemoteWorld,
        *,
        session: ClientSession | None = None,
    ) -> None:
        super().__init__()
        self.world = world
        self.session = session
        self._last_session_status: str | None = None
        self._quit_action: QAction | None = None
        self._help_action: QAction | None = None
        self._known_revision = world.revision
        self._solar_clock = _SolarUiClock()
        self._speech_signature_value = self._speech_signature()
        self._inventory_source: tuple[str, int] | None = None
        #: Locally selected slot for each hand ("right"/"left"), 0-based.
        self.selected_hand_slots: dict[str, int] = {"right": 0, "left": 0}
        self._backpack_open = False
        self._body_panel_open = False
        self.map_window: MapWindow | None = None
        self._chat_active = False
        self._chat_signature_value: object | None = None
        self._chat_status_source: str | None = None
        self._account_logged_out = False
        #: Target of the latest async sleep command (None when none in flight).
        self._sleep_command_target: bool | None = None
        self.logout_button: QPushButton | None = None

        central = QWidget(self)
        central.setObjectName("appRoot")
        root = QVBoxLayout(central)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        self.canvas = GameCanvas(world, central, session=session)

        root.addWidget(self._build_topbar(central))
        root.addWidget(self.canvas, 1)
        self._build_inventory_widgets(central, root)
        self._build_chat_widgets()
        self.body_panel = BodyStatusPanel(self.canvas)
        self.ecology_debug_panel = EcologyDebugPanel(
            self.canvas,
            fetch=getattr(self.world, "fetch_ecology_debug", None),
        )
        root.addWidget(self._build_bottombar(central))
        self.canvas.worldChanged.connect(self._refresh_hud)
        self.canvas.worldError.connect(self._on_world_error)
        self.canvas.movementBlocked.connect(self._on_movement_blocked)
        self.canvas.mapRequested.connect(self._toggle_map)
        self.canvas.chatRequested.connect(self._focus_chat_input)
        self.canvas.bodyPanelToggled.connect(self._toggle_body_panel)
        if session is not None:
            session.on_blocked = self._on_movement_blocked
            session.on_command_result = self._on_session_command_result
            session.start()
            self._last_session_status = session.status
        self._hint_timer = QTimer(self)
        self._hint_timer.setSingleShot(True)
        self._hint_timer.setInterval(1600)
        self._hint_timer.timeout.connect(self._restore_hint)
        central.setStyleSheet(self._stylesheet())
        self.setCentralWidget(central)
        self.setWindowIcon(logo_icon())
        self.setMinimumSize(920, 560)
        self.resize(1000, 720)

        self._install_shortcuts()
        self._refresh_hud()
        self._poll_timer: QTimer | None = None
        self._session_pump_timer: QTimer | None = None
        self._session_view_timer: QTimer | None = None
        # Solar UI advances on its own clock; it never waits for a revision
        # change or a network response just to move the sun.
        self._solar_timer = QTimer(self)
        self._solar_timer.setInterval(SOLAR_REFRESH_MS)
        self._solar_timer.timeout.connect(self._refresh_solar)
        self._solar_timer.start()
        if session is None:
            self._poll_timer = QTimer(self)
            self._poll_timer.setInterval(120)
            self._poll_timer.timeout.connect(self._poll_world)
            self._poll_timer.start()
        else:
            self._session_pump_timer = QTimer(self)
            self._session_pump_timer.setInterval(33)
            self._session_pump_timer.timeout.connect(self._pump_session)
            self._session_pump_timer.start()
            self._session_view_timer = QTimer(self)
            self._session_view_timer.setInterval(120)
            self._session_view_timer.timeout.connect(self._request_session_view)
            self._session_view_timer.start()
        self.canvas.setFocus()

    # -------------------------------------------------------------- chrome

    @staticmethod
    def _stylesheet() -> str:
        return """
        QWidget#appRoot { background-color: #0b120e; }
        QFrame#topbar {
            background: qlineargradient(x1:0, y1:0, x2:0, y2:1, stop:0 #131e17, stop:1 #0f1813);
            border: none;
            border-bottom: 1px solid #1e2d24;
        }
        QLabel#brand {
            color: #f1f7f2;
            font-family: 'Segoe UI', 'Microsoft YaHei UI';
            font-size: 14pt;
            font-weight: 600;
        }
        QLabel#subtitle {
            color: #7f9585;
            font-family: 'Segoe UI', 'Microsoft YaHei UI';
            font-size: 8.5pt;
        }
        QLabel#chip {
            color: #d8e5da;
            background-color: #19261e;
            border: 1px solid #293a2f;
            border-radius: 13px;
            padding: 5px 12px;
            font-family: 'Segoe UI', 'Microsoft YaHei UI';
            font-size: 9pt;
        }
        QPushButton#button {
            color: #dbe8df;
            background-color: #1a2820;
            border: 1px solid #2c3e32;
            border-radius: 9px;
            padding: 6px 14px;
            font-family: 'Segoe UI', 'Microsoft YaHei UI';
            font-size: 9.5pt;
        }
        QPushButton#button:hover { background-color: #22362a; border-color: #3a5243; }
        QPushButton#button:pressed { background-color: #16231b; }
        QPushButton#button:checked {
            background-color: #347c58;
            border-color: #52a37b;
            color: #f4fff8;
        }
        QPushButton#button:checked:hover { background-color: #3b8862; border-color: #5ab58a; }
        QPushButton#primaryButton {
            color: #f4fff8;
            background-color: #327150;
            border: 1px solid #3e8560;
            border-radius: 9px;
            padding: 6px 14px;
            font-family: 'Segoe UI', 'Microsoft YaHei UI';
            font-size: 9.5pt;
            font-weight: 600;
        }
        QPushButton#primaryButton:hover { background-color: #3b805b; border-color: #4a9270; }
        QPushButton#primaryButton:pressed { background-color: #286143; }
        QPushButton#iconButton {
            color: #dbe8df;
            background-color: #1a2820;
            border: 1px solid #2c3e32;
            border-radius: 17px;
            font-family: 'Segoe UI';
            font-size: 11pt;
            font-weight: 600;
            padding: 0px;
        }
        QPushButton#iconButton:hover { background-color: #22362a; border-color: #3a5243; }
        QFrame#bottombar {
            background-color: #0a110d;
            border: none;
            border-top: 1px solid #17231c;
        }
        QFrame#handBar {
            background-color: #0a110d;
            border: none;
            border-top: 1px solid #17231c;
        }
        QLabel#handLabelRight {
            color: #8fcdad;
            font-family: 'Segoe UI', 'Microsoft YaHei UI';
            font-size: 8.5pt;
            font-weight: 600;
        }
        QLabel#handLabelLeft {
            color: #95b8e6;
            font-family: 'Segoe UI', 'Microsoft YaHei UI';
            font-size: 8.5pt;
            font-weight: 600;
        }
        QFrame#backpackPanel {
            background-color: #0c1510;
            border: 1px solid #2c3e32;
            border-radius: 12px;
        }
        QLabel#inventoryTitle {
            color: #a9c2b0;
            font-family: 'Segoe UI', 'Microsoft YaHei UI';
            font-size: 8.5pt;
        }
        QLabel#hint {
            color: #819586;
            font-family: 'Segoe UI', 'Microsoft YaHei UI';
            font-size: 8.5pt;
        }
        QLabel#path {
            color: #627769;
            font-family: 'Cascadia Mono', 'Consolas';
            font-size: 8pt;
        }
        QFrame#chatPanel {
            background-color: rgba(9, 17, 12, 226);
            border: 1px solid #2c4435;
            border-radius: 10px;
        }
        QLabel#chatTitle {
            color: #a9c2b0;
            font-family: 'Segoe UI', 'Microsoft YaHei UI';
            font-size: 8.5pt;
            font-weight: 600;
        }
        QLabel#chatHint {
            color: #7f9585;
            font-family: 'Segoe UI', 'Microsoft YaHei UI';
            font-size: 8pt;
        }
        QTextBrowser#chatLog {
            background-color: rgba(7, 14, 10, 180);
            border: 1px solid #1f3327;
            border-radius: 6px;
            color: #e5f0e7;
            font-family: 'Segoe UI', 'Microsoft YaHei UI';
            font-size: 9pt;
            padding: 3px 5px;
        }
        QLineEdit#chatInput {
            background-color: #14241a;
            border: 1px solid #4f8c6a;
            border-radius: 6px;
            color: #f1f7f2;
            font-family: 'Segoe UI', 'Microsoft YaHei UI';
            font-size: 9.5pt;
            padding: 4px 6px;
            selection-background-color: #327150;
        }
        QLabel#chatStatus {
            color: #a9c6d8;
            font-family: 'Segoe UI', 'Microsoft YaHei UI';
            font-size: 8pt;
        }
        QFrame#ecologyDebugPanel {
            background-color: rgba(9, 17, 12, 235);
            border: 1px solid #3a5243;
            border-radius: 8px;
        }
        QLabel#ecologyDebugTitle {
            color: #f1f7f2;
            font-family: 'Segoe UI', 'Microsoft YaHei UI';
            font-size: 9pt;
            font-weight: 600;
        }
        QLabel#ecologyDebugHint {
            color: #7f9585;
            font-family: 'Segoe UI', 'Microsoft YaHei UI';
            font-size: 8pt;
        }
        QLabel#ecologyDebugBody {
            color: #d8e5da;
            font-family: 'Cascadia Mono', 'Consolas';
            font-size: 8pt;
        }
        QLabel#ecologyDebugStatus {
            color: #a9c6d8;
            font-family: 'Segoe UI', 'Microsoft YaHei UI';
            font-size: 8pt;
        }
        QFrame#bodyPanel {
            background-color: rgba(9, 17, 12, 218);
            border: 1px solid #2c4435;
            border-radius: 9px;
        }
        QLabel#bodyTitle {
            color: #d8e5da;
            font-family: 'Segoe UI', 'Microsoft YaHei UI';
            font-size: 8.5pt;
            font-weight: 600;
        }
        QLabel#bodyHint {
            color: #819586;
            font-family: 'Segoe UI', 'Microsoft YaHei UI';
            font-size: 7.5pt;
        }
        QLabel#bodySymptoms {
            color: #f0d797;
            font-family: 'Segoe UI', 'Microsoft YaHei UI';
            font-size: 9pt;
            font-weight: 600;
        }
        QLabel#bodyRest {
            color: #a9d7ff;
            background-color: #1a2c3a;
            border-radius: 7px;
            padding: 1px 6px;
            font-family: 'Segoe UI', 'Microsoft YaHei UI';
            font-size: 7.5pt;
        }
        QLabel#bodyNeedName {
            color: #8fa697;
            font-family: 'Segoe UI', 'Microsoft YaHei UI';
            font-size: 8pt;
        }
        QLabel#bodyNeedValue {
            color: #e5f0e7;
            font-family: 'Segoe UI', 'Microsoft YaHei UI';
            font-size: 8.5pt;
            font-weight: 600;
        }
        QLabel#bodyCondition {
            color: #ffcf99;
            font-family: 'Segoe UI', 'Microsoft YaHei UI';
            font-size: 8pt;
        }
        """

    def _build_topbar(self, parent: QWidget) -> QFrame:
        topbar = QFrame(parent)
        topbar.setObjectName("topbar")
        topbar.setFrameShape(QFrame.Shape.NoFrame)
        topbar.setFixedHeight(64)
        layout = QHBoxLayout(topbar)
        layout.setContentsMargins(12, 8, 12, 8)
        layout.setSpacing(5)

        layout.addWidget(LogoWidget(topbar))
        brand = QVBoxLayout()
        brand.setSpacing(0)
        self.brand_label = QLabel(WINDOW_TITLE, topbar)
        self.brand_label.setObjectName("brand")
        self.brand_label.setTextFormat(Qt.TextFormat.PlainText)
        subtitle = QLabel("世界客户端 · 空地 · 种子驱动区块", topbar)
        subtitle.setObjectName("subtitle")
        brand.addWidget(self.brand_label)
        brand.addWidget(subtitle)
        layout.addLayout(brand)

        self.seed_label = QLabel("", topbar)
        self.seed_label.setObjectName("chip")
        self.seed_label.setTextFormat(Qt.TextFormat.PlainText)
        self.seed_label.setAccessibleName("世界种子")
        layout.addWidget(self.seed_label)

        self.stats_label = QLabel("", topbar)
        self.stats_label.setObjectName("chip")
        self.stats_label.setTextFormat(Qt.TextFormat.PlainText)
        self.stats_label.setAccessibleName("位置、区块与已生成数量")
        layout.addWidget(self.stats_label)
        layout.addStretch(1)

        self.solar_label = QLabel("", topbar)
        self.solar_label.setObjectName("chip")
        self.solar_label.setTextFormat(Qt.TextFormat.PlainText)
        self.solar_label.setAccessibleName("本地太阳时")
        self.solar_label.setToolTip(SOLAR_CHIP_TOOLTIP)
        self.solar_label.setVisible(False)
        layout.addWidget(self.solar_label)

        help_button = QPushButton("?")
        help_button.setObjectName("iconButton")
        help_button.setAccessibleName("操作说明")
        help_button.setToolTip("操作说明（F1）")
        help_button.setFixedSize(34, 34)
        help_button.setAutoDefault(False)
        help_button.setDefault(False)
        help_button.clicked.connect(self._show_help)
        layout.addWidget(help_button)
        if getattr(self.world, "account_name", None):
            self.logout_button = QPushButton("退出角色", topbar)
            self.logout_button.setObjectName("button")
            self.logout_button.setAccessibleName("退出当前账号角色")
            self.logout_button.setToolTip("退出账号角色（撤销登录凭据并隐藏角色）")
            self.logout_button.setAutoDefault(False)
            self.logout_button.setDefault(False)
            self.logout_button.clicked.connect(self._logout_account)
            layout.addWidget(self.logout_button)
        return topbar

    def _build_inventory_widgets(self, parent: QWidget, root: QVBoxLayout) -> None:
        """Create the two always-visible hand groups and the floating backpack."""
        bar = QFrame(parent)
        bar.setObjectName("handBar")
        bar.setFrameShape(QFrame.Shape.NoFrame)
        layout = QHBoxLayout(bar)
        layout.setContentsMargins(0, 4, 0, 5)
        layout.setSpacing(18)
        layout.addStretch(1)
        layout.addWidget(self._build_hand_group(bar, "right"))
        layout.addWidget(self._build_hand_group(bar, "left"))
        layout.addStretch(1)
        root.addWidget(bar)
        self.hand_bar = bar
        self.hand_widgets: dict[str, InventoryWidget] = {
            "right": self.right_hand,
            "left": self.left_hand,
        }

        # The backpack floats over the lower part of the map, so opening it
        # neither resizes the canvas nor triggers extra view requests.
        self.backpack_panel = QFrame(self.canvas)
        self.backpack_panel.setObjectName("backpackPanel")
        self.backpack_panel.setFrameShape(QFrame.Shape.NoFrame)
        panel_layout = QVBoxLayout(self.backpack_panel)
        panel_layout.setContentsMargins(10, 8, 10, 10)
        panel_layout.setSpacing(4)
        title = QLabel(
            "背包  ·  Tab / I 开关  ·  先点来源格，再点目标格：移动 / 合并 / 交换（可与手槽互移）",
            self.backpack_panel,
        )
        title.setObjectName("inventoryTitle")
        title.setTextFormat(Qt.TextFormat.PlainText)
        title.setAlignment(Qt.AlignmentFlag.AlignCenter)
        panel_layout.addWidget(title)
        self.backpack = InventoryWidget("backpack", self.backpack_panel)
        row = QHBoxLayout()
        row.setContentsMargins(0, 0, 0, 0)
        row.addStretch(1)
        row.addWidget(self.backpack)
        row.addStretch(1)
        panel_layout.addLayout(row)
        self.backpack_panel.hide()
        self.backpack_panel.adjustSize()

        self.right_hand.slotClicked.connect(self._on_inventory_slot_clicked)
        self.left_hand.slotClicked.connect(self._on_inventory_slot_clicked)
        self.backpack.slotClicked.connect(self._on_inventory_slot_clicked)
        self.canvas.interactRequested.connect(self._interact)
        self.canvas.inventoryPanelToggled.connect(self._toggle_backpack)
        self.canvas.handSelectionChanged.connect(self._select_hand_slot)
        self.canvas.useItemRequested.connect(self._use_hand)
        self.canvas.restToggleRequested.connect(self._toggle_rest)
        self.canvas.sleepToggleRequested.connect(self._toggle_sleep)

    def _build_hand_group(self, parent: QWidget, hand: str) -> QWidget:
        """Create one labelled 3-slot hand group and store its widgets."""
        group = QWidget(parent)
        group.setObjectName(f"{hand}HandGroup")
        group_layout = QVBoxLayout(group)
        group_layout.setContentsMargins(0, 0, 0, 0)
        group_layout.setSpacing(2)
        if hand == "right":
            title = "右手 · 1–3"
            accessible = "右手槽位：数字键 1、2、3 选择"
            object_name = "handLabelRight"
        else:
            title = "左手 · Ctrl+1–3"
            accessible = "左手槽位：Ctrl+1、Ctrl+2、Ctrl+3 选择"
            object_name = "handLabelLeft"
        label = QLabel(title, group)
        label.setObjectName(object_name)
        label.setTextFormat(Qt.TextFormat.PlainText)
        label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        label.setAccessibleName(accessible)
        group_layout.addWidget(label)
        widget = InventoryWidget(_HAND_CONTAINERS[hand], group)
        group_layout.addWidget(widget)
        setattr(self, f"{hand}_hand", widget)
        setattr(self, f"{hand}_hand_label", label)
        setattr(self, f"{hand}_hand_group", group)
        return group

    def _position_backpack_panel(self) -> None:
        panel = self.backpack_panel
        panel.adjustSize()
        x = max(6, (self.canvas.width() - panel.width()) // 2)
        y = max(6, self.canvas.height() - panel.height() - 14)
        panel.move(x, y)
        panel.raise_()

    def _build_chat_widgets(self) -> None:
        """Create the nearby-chat dialog, hidden until Enter opens it."""
        panel = QFrame(self.canvas)
        panel.setObjectName("chatPanel")
        panel.setFrameShape(QFrame.Shape.NoFrame)
        panel.setFixedWidth(360)
        layout = QVBoxLayout(panel)
        layout.setContentsMargins(10, 7, 10, 9)
        layout.setSpacing(4)
        header = QHBoxLayout()
        header.setContentsMargins(0, 0, 0, 0)
        title = QLabel("附近聊天", panel)
        title.setObjectName("chatTitle")
        title.setTextFormat(Qt.TextFormat.PlainText)
        header.addWidget(title)
        header.addStretch(1)
        self.chat_hint_label = QLabel("Enter 发言", panel)
        self.chat_hint_label.setObjectName("chatHint")
        self.chat_hint_label.setTextFormat(Qt.TextFormat.PlainText)
        header.addWidget(self.chat_hint_label)
        layout.addLayout(header)
        self.chat_log = QTextBrowser(panel)
        self.chat_log.setObjectName("chatLog")
        self.chat_log.setReadOnly(True)
        self.chat_log.setOpenLinks(False)
        self.chat_log.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.chat_log.setHorizontalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAlwaysOff
        )
        self.chat_log.setVerticalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAsNeeded
        )
        self.chat_log.setFixedHeight(126)
        layout.addWidget(self.chat_log)
        self.chat_input = ChatLineEdit(panel)
        self.chat_input.setObjectName("chatInput")
        self.chat_input.setPlaceholderText("输入消息，Enter 发送，Esc 取消")
        self.chat_input.setMaxLength(160)
        self.chat_input.returnPressed.connect(self._submit_chat)
        self.chat_input.escapePressed.connect(self._cancel_chat_input)
        self.chat_input.focusLost.connect(self._on_chat_input_focus_lost)
        self.chat_input.hide()
        layout.addWidget(self.chat_input)
        self.chat_status_label = QLabel("", panel)
        self.chat_status_label.setObjectName("chatStatus")
        self.chat_status_label.setTextFormat(Qt.TextFormat.PlainText)
        self.chat_status_label.setWordWrap(True)
        self.chat_status_label.hide()
        layout.addWidget(self.chat_status_label)
        self.chat_panel = panel
        panel.adjustSize()
        panel.hide()

    def _position_chat_panel(self) -> None:
        if not hasattr(self, "chat_panel"):
            return
        panel = self.chat_panel
        panel.adjustSize()
        x = 12
        y = max(8, self.canvas.height() - panel.height() - 10)
        panel.move(x, y)
        panel.raise_()

    def _set_game_shortcuts_enabled(
        self,
        enabled: bool,
        *,
        include_chat: bool = True,
    ) -> None:
        actions = list(getattr(self, "_inventory_actions", ()))
        names = ["_map_action", "_help_action", "_ecology_debug_action"]
        if include_chat:
            names.append("_chat_action")
        for name in names:
            action = getattr(self, name, None)
            if action is not None:
                actions.append(action)
        for action in actions:
            action.setEnabled(bool(enabled))

    def _restore_chat_shortcut(self) -> None:
        action = getattr(self, "_chat_action", None)
        if action is not None and not self._chat_active:
            action.setEnabled(True)

    def _focus_chat_input(self) -> None:
        if self._chat_active:
            self.chat_input.setFocus()
            return
        self._chat_active = True
        self.chat_panel.show()
        self._show_chat_status("")
        self.chat_input.clear()
        self.chat_input.show()
        self._set_game_shortcuts_enabled(False)
        # Entering chat moves focus away from the canvas; stop any held-key
        # walk so the character does not keep moving while the user types.
        self.canvas._held_move_keys.clear()
        self.canvas._move_repeat_timer.stop()
        # The panel was hidden, so force a fresh render of the newest history
        # and make sure the freshly shown view lands on the latest message.
        self._chat_signature_value = None
        self._refresh_chat()
        self.chat_input.setFocus(Qt.FocusReason.ShortcutFocusReason)
        self._position_chat_panel()
        self._scroll_chat_to_bottom()
        QTimer.singleShot(0, self._scroll_chat_to_bottom)

    def _deactivate_chat_input(
        self,
        *,
        restore_focus: bool = True,
        clear: bool = False,
    ) -> None:
        if clear:
            self.chat_input.clear()
        self._chat_active = False
        self.chat_input.hide()
        self.chat_panel.hide()
        # Re-enable the Enter shortcut only after the current Return/Escape
        # key event has finished; otherwise that same key can immediately
        # reopen the composer from the canvas focus we just restored.
        self._set_game_shortcuts_enabled(True, include_chat=False)
        QTimer.singleShot(0, self._restore_chat_shortcut)
        self._position_chat_panel()
        if restore_focus and hasattr(self, "canvas"):
            self.canvas.setFocus()

    def _on_chat_input_focus_lost(self) -> None:
        if not self._chat_active:
            return
        # Focus moved elsewhere (for example a deliberate click on another
        # control): leave edit mode without stealing focus back.
        self._deactivate_chat_input(restore_focus=False)

    def _cancel_chat_input(self) -> None:
        self.chat_input.clear()
        self._deactivate_chat_input(restore_focus=True)

    def _show_chat_status(
        self,
        message: str,
        *,
        error: bool = False,
        source: str = "local",
    ) -> None:
        if not hasattr(self, "chat_status_label"):
            return
        self._chat_status_source = source if message else None
        if not message:
            self.chat_status_label.clear()
            self.chat_status_label.hide()
        else:
            self.chat_status_label.setText(message)
            self.chat_status_label.setStyleSheet(
                "color: #ffb38a;" if error else "color: #a9c6d8;"
            )
            self.chat_status_label.show()
        self._position_chat_panel()

    def _submit_chat(self) -> None:
        if not self._chat_active and not self.chat_input.isVisible():
            return
        text = self.chat_input.text().strip()
        if not text:
            self._show_chat_status("消息不能为空；输入内容后按 Enter 发送，Esc 取消。")
            self.chat_input.setFocus()
            return
        if self.session is not None:
            try:
                self.session.queue_command({"action": "say", "text": text})
            except (RuntimeError, ValueError) as error:
                self._show_chat_status(f"聊天发送失败：{error}", error=True)
                self.chat_input.setFocus()
                return
            # A successful send keeps the dialog open and focused for the next
            # message; only Escape/focus loss closes it.
            self.chat_input.clear()
            self.chat_input.setFocus()
            self._show_chat_status("已发送，等待服务器确认…", source="send")
            return
        try:
            self.world.command({"action": "say", "text": text})
        except (WorldError, OSError) as error:
            self._show_chat_status(f"聊天发送失败：{error}", error=True)
            self.chat_input.setFocus()
            return
        self.chat_input.clear()
        self.chat_input.setFocus()
        self._show_chat_status("已发送", source="send")
        try:
            self.world.refresh_view(*self.canvas.view_size())
        except (WorldError, OSError) as error:
            self._show_chat_status(f"已发送，但刷新聊天失败：{error}", error=True)
            return
        self._refresh_hud()
        self.canvas.update()

    def _scroll_chat_to_bottom(self) -> None:
        if not hasattr(self, "chat_log"):
            return
        scrollbar = self.chat_log.verticalScrollBar()
        scrollbar.setValue(scrollbar.maximum())

    def _refresh_chat(self) -> None:
        if not hasattr(self, "chat_log"):
            return
        raw_messages = getattr(self.world, "chat", ()) or ()
        try:
            messages = tuple(raw_messages)[-MAX_CHAT_MESSAGES:]
        except TypeError:
            messages = ()
        signature = tuple(
            tuple(
                _chat_field(message, field, None)
                for field in ("id", "at", "actor_id", "name", "kind", "text", "x", "y")
            )
            for message in messages
        )
        if signature == self._chat_signature_value:
            return
        self._chat_signature_value = signature
        self_actor_id = str(getattr(self.world, "actor_id", "") or "")
        blocks: list[str] = []
        for message in messages:
            raw_at = _chat_field(message, "at", None)
            actor_id = str(_chat_field(message, "actor_id", "") or "")
            name = _chat_field(message, "name", None)
            if not isinstance(name, str) or not name.strip():
                name = actor_id or "?"
            kind = str(_chat_field(message, "kind", "") or "")
            text = _chat_field(message, "text", "")
            if not isinstance(text, str) or text.strip() == "":
                continue
            stamp = ""
            if not isinstance(raw_at, bool) and isinstance(raw_at, (int, float)):
                try:
                    if math.isfinite(float(raw_at)):
                        stamp = time.strftime(
                            "%H:%M",
                            time.localtime(float(raw_at)),
                        )
                except (OSError, OverflowError, ValueError):
                    stamp = ""
            if actor_id == self_actor_id:
                name_color = "#bfe0ff"
            elif kind == "ai":
                name_color = "#ffd992"
            else:
                name_color = "#d8e4db"
            time_html = (
                f'<span style="color:#7f9585;">[{stamp}]</span> '
                if stamp
                else ""
            )
            text_html = html.escape(text).replace("\n", "<br>")
            blocks.append(
                '<div style="margin:1px 0;">'
                f"{time_html}"
                f'<span style="color:{name_color}; font-weight:600;">'
                f"{html.escape(name)}</span>"
                '<span style="color:#7f9585;">：</span>'
                f'<span style="color:#e5f0e7;">{text_html}</span>'
                "</div>"
            )
        if blocks:
            self.chat_log.setHtml("".join(blocks))
        else:
            self.chat_log.setHtml(
                '<span style="color:#819586;">'
                "附近还没有公开聊天。按 Enter 发言。"
                "</span>"
            )
        self._scroll_chat_to_bottom()
        QTimer.singleShot(0, self._scroll_chat_to_bottom)
        if self._chat_status_source == "send":
            self._show_chat_status("")

    def _build_bottombar(self, parent: QWidget) -> QFrame:
        bottombar = QFrame(parent)
        bottombar.setObjectName("bottombar")
        bottombar.setFrameShape(QFrame.Shape.NoFrame)
        bottombar.setFixedHeight(32)
        layout = QHBoxLayout(bottombar)
        layout.setContentsMargins(16, 4, 16, 8)
        layout.setSpacing(10)
        self.hint_label = QLabel(HINT_TEXT, bottombar)
        self.hint_label.setObjectName("hint")
        self.hint_label.setTextFormat(Qt.TextFormat.PlainText)
        layout.addWidget(self.hint_label)
        layout.addStretch(1)
        self.path_label = QLabel("", bottombar)
        self.path_label.setObjectName("path")
        self.path_label.setTextFormat(Qt.TextFormat.PlainText)
        layout.addWidget(self.path_label)
        return bottombar

    def _install_shortcuts(self) -> None:
        self._quit_action = QAction(self)
        self._quit_action.setShortcut(QKeySequence("Ctrl+Q"))
        self._quit_action.triggered.connect(self.close)
        self.addAction(self._quit_action)

        self._help_action = QAction(self)
        self._help_action.setShortcut(QKeySequence("F1"))
        self._help_action.triggered.connect(self._show_help)
        self.addAction(self._help_action)

        self._map_action = QAction(self)
        self._map_action.setShortcut(QKeySequence("M"))
        self._map_action.setAutoRepeat(False)
        self._map_action.triggered.connect(self._toggle_map)
        self.addAction(self._map_action)

        self._chat_action = QAction(self)
        self._chat_action.setShortcuts(
            [QKeySequence("Return"), QKeySequence("Enter")]
        )
        self._chat_action.setAutoRepeat(False)
        self._chat_action.triggered.connect(self._focus_chat_input)
        self.addAction(self._chat_action)

        self._ecology_debug_action = QAction(self)
        self._ecology_debug_action.setShortcut(QKeySequence("F3"))
        self._ecology_debug_action.setAutoRepeat(False)
        self._ecology_debug_action.triggered.connect(self._toggle_ecology_debug)
        self.addAction(self._ecology_debug_action)

        # Window-level shortcuts keep the inventory keys working even while a
        # focusable button owns the focus. Tab in particular is otherwise eaten
        # by Qt's focus traversal before the canvas sees the key. Auto-repeat is
        # disabled so holding E/F/R/H/1-3/Tab/I does not spam commands or toggles.
        self._inventory_actions: list[QAction] = []

        def add_inventory_action(shortcut: str, callback) -> None:
            action = QAction(self)
            action.setShortcut(QKeySequence(shortcut))
            action.setAutoRepeat(False)
            action.triggered.connect(callback)
            self.addAction(action)
            self._inventory_actions.append(action)

        add_inventory_action("Tab", self._toggle_backpack)
        add_inventory_action("I", self._toggle_backpack)
        add_inventory_action("E", self._interact)
        for index in range(HAND_SIZE):
            add_inventory_action(
                str(index + 1),
                lambda _checked=False, value=index: self._select_hand_slot(
                    "right", value
                ),
            )
            add_inventory_action(
                f"Ctrl+{index + 1}",
                lambda _checked=False, value=index: self._select_hand_slot(
                    "left", value
                ),
            )
        add_inventory_action("F", lambda _checked=False: self._use_hand("right"))
        add_inventory_action("Ctrl+F", lambda _checked=False: self._use_hand("left"))
        add_inventory_action("R", lambda _checked=False: self._toggle_rest())
        add_inventory_action("Ctrl+R", lambda _checked=False: self._toggle_sleep())
        add_inventory_action("H", lambda _checked=False: self._toggle_body_panel())

    # -------------------------------------------------------------- state

    def _display_save_path(self) -> str:
        path = self.world.save_path
        try:
            return str(path.resolve().relative_to(Path.cwd().resolve()))
        except ValueError:
            return str(path)

    # -------------------------------------------------------------- inventory UI

    def _world_inventory(self) -> dict:
        normalized = normalize_inventory(getattr(self.world, "inventory", None))
        return normalized if normalized is not None else empty_inventory()

    def _refresh_inventory_views(self) -> None:
        if not hasattr(self, "right_hand"):
            return
        inventory = self._world_inventory()
        source = self._inventory_source
        for hand, widget in self.hand_widgets.items():
            container = _HAND_CONTAINERS[hand]
            widget.set_inventory(inventory)
            widget.set_selected_index(self.selected_hand_slots.get(hand, 0))
            widget.set_source_index(
                source[1]
                if source is not None and source[0] == container
                else None
            )
        self.backpack.set_inventory(inventory)
        self.backpack.set_source_index(
            source[1] if source is not None and source[0] == "backpack" else None
        )

    def _show_hint(self, message: str, *, color: str = "#ffd68a") -> None:
        self.hint_label.setText(message)
        self.hint_label.setStyleSheet(f"color: {color};")
        self._hint_timer.start()

    @staticmethod
    def _container_label(container: str) -> str:
        return _INVENTORY_CONTAINER_LABELS.get(container, container)

    def _show_command_result(self, action: str, payload: dict | None) -> None:
        result = payload.get("result") if isinstance(payload, dict) else None
        if not isinstance(result, dict):
            result = {}
        if action == "interact":
            collected = result.get("collected")
            if isinstance(collected, dict):
                item = str(collected.get("item", ""))
                count = collected.get("count", 1)
                hint = f"采集到 {item_name(item)} ×{count}"
                source = collected.get("source")
                if isinstance(source, dict) and source.get("kind") == "flower":
                    regrows_at = source.get("regrowsAt")
                    if isinstance(regrows_at, (int, float)) and not isinstance(regrows_at, bool):
                        remaining = max(0, int(round(regrows_at - time.time())))
                        hint += f"，约 {remaining} 秒后再生"
                self._show_hint(hint, color="#a9e6bf")
            else:
                drink = result.get("drink")
                if isinstance(drink, dict):
                    hydration = drink.get("hydration")
                    if (
                        isinstance(hydration, (int, float))
                        and not isinstance(hydration, bool)
                    ):
                        self._show_hint(
                            f"喝下清水，水分 +{hydration:g}", color="#a9e6bf"
                        )
                    else:
                        self._show_hint("喝下清水", color="#a9e6bf")
                elif result.get("reason") == "inventory_full":
                    self._show_hint("物品栏已满，无法采集")
                else:
                    self._show_hint("附近没有可采集的目标")
            return
        if action == "use_item":
            if result.get("used"):
                if isinstance(result.get("campfire"), dict):
                    self._show_hint("已点燃篝火，靠近后按 R 休息", color="#ffd68a")
                else:
                    item = result.get("item")
                    label = (
                        item_name(item)
                        if isinstance(item, str) and item
                        else "物品"
                    )
                    self._show_hint(f"使用了 {label}", color="#a9e6bf")
            else:
                reason = result.get("reason")
                messages = {
                    "empty_slot": "这个手槽是空的",
                    "not_enough_twigs": "枯枝不足，无法点燃篝火（需要 3 根）",
                    "no_campfire_site": "附近没有可点燃篝火的位置",
                    "not_usable": "这个物品不能使用",
                }
                self._show_hint(messages.get(reason, "无法使用该物品"))
            return
        if action == "rest":
            resting = result.get("resting")
            if resting is True:
                self._show_hint("开始在篝火旁休息", color="#a9e6bf")
            elif result.get("reason") == "campfire_required":
                self._show_hint("无法休息：需要靠近篝火（2 格内）")
            elif resting is False:
                self._show_hint("已停止休息", color="#a9e6bf")
            return
        if action == "sleep":
            sleeping = result.get("sleeping")
            reason = result.get("reason")
            if reason is not None:
                if reason == "downed":
                    self._show_hint("无法睡眠：当前状态无法行动")
                else:
                    self._show_hint("无法睡眠：服务端未接受睡眠请求")
                return
            if isinstance(sleeping, bool):
                # The command result is authoritative for the next Ctrl+R
                # toggle, so apply it before the next view refresh arrives.
                self.world.sleeping = sleeping
                if sleeping:
                    # Sleeping and resting are mutually exclusive server-side.
                    self.world.resting = False
                    self.world.sleep_quality = _finite_body_number(
                        result.get("sleepQuality")
                    )
                    elapsed = _finite_body_number(result.get("sleepElapsed"))
                    self.world.sleep_elapsed = (
                        elapsed
                        if elapsed is not None and elapsed >= 0.0
                        else 0.0
                    )
                    raw_can_wake = result.get("sleepCanWake")
                    self.world.sleep_can_wake = (
                        raw_can_wake
                        if isinstance(raw_can_wake, bool)
                        else self.world.sleep_elapsed >= SLEEP_MIN_GAME_HOURS
                    )
                else:
                    self.world.sleep_quality = None
                    self.world.sleep_elapsed = 0.0
                    self.world.sleep_can_wake = False
                self._refresh_body_panel()
            if sleeping is True:
                quality_label = _sleep_quality_label(result.get("sleepQuality"))
                hint = (
                    f"开始睡眠：至少 {SLEEP_MIN_GAME_HOURS:.1f} 游戏小时"
                    "（4 分钟），睡满后按 Ctrl+R 醒来"
                )
                if quality_label is not None:
                    hint += f" · 质量 {quality_label}"
                self._show_hint(hint, color="#a9e6bf")
            elif sleeping is False:
                self._show_hint("已醒来", color="#a9e6bf")
            else:
                self._show_hint("无法睡眠：服务端未确认睡眠状态")
            return
        if action == "inventory_move":
            if result.get("moved"):
                self._show_hint("已移动物品", color="#a9e6bf")
            else:
                self._show_hint("物品栏没有变化")
            return

    def _on_session_command_result(self, action, payload, error) -> None:
        if error is not None:
            if action == "sleep":
                waking = self._sleep_command_target is False
                if self._sleep_command_target is None:
                    waking = bool(getattr(self.world, "sleeping", False))
                self._sleep_command_target = None
                prefix = "还不能醒来" if waking else "无法睡眠"
                self._show_hint(f"{prefix}：{error}")
            else:
                self._show_hint(f"操作失败：{error}")
            if action == "say":
                self._show_chat_status(f"聊天发送失败：{error}", error=True)
        else:
            if action == "sleep":
                self._sleep_command_target = None
            self._show_command_result(action, payload)
        self._refresh_inventory_views()
        self.canvas.update()

    def _interact(self) -> None:
        command = {"action": "interact"}
        if self.session is not None:
            try:
                self.session.queue_command(command)
            except (RuntimeError, ValueError) as error:
                self._show_hint(f"无法采集：{error}")
            else:
                self._show_hint("正在采集…", color="#cfe3d5")
            self.canvas.setFocus()
            return
        try:
            response = self.world.command(command)
        except (WorldError, OSError) as error:
            self._show_hint(f"无法采集：{error}")
            self.canvas.setFocus()
            return
        self._show_command_result("interact", response)
        self._refresh_after_command()
        self.canvas.setFocus()

    def _refresh_after_command(self) -> None:
        try:
            self.world.refresh_view(*self.canvas.view_size())
        except (WorldError, OSError) as error:
            self._on_world_error(str(error))
        self._refresh_hud()
        self.canvas.update()

    def _game_input_blocked(self) -> bool:
        """Whether chat or a dialog currently owns the keyboard."""
        if getattr(self, "_chat_active", False):
            return True
        map_window = getattr(self, "map_window", None)
        if map_window is not None and map_window.isVisible():
            return True
        modal = QApplication.activeModalWidget()
        return modal is not None

    def _use_hand(self, hand: str) -> None:
        """Use the locally selected slot of one hand (F / Ctrl+F)."""
        if hand not in _HAND_LABELS or self._game_input_blocked():
            return
        slot = self.selected_hand_slots.get(hand, 0)
        if (
            isinstance(slot, bool)
            or not isinstance(slot, int)
            or not 0 <= slot < HAND_SIZE
        ):
            slot = 0
        label = _HAND_LABELS[hand]
        command = {"action": "use_item", "hand": hand, "slot": slot}
        if self.session is not None:
            try:
                self.session.queue_command(command)
            except (RuntimeError, ValueError) as error:
                self._show_hint(f"无法使用{label}物品：{error}")
            else:
                self._show_hint(
                    f"正在使用{label}第 {slot + 1} 格…", color="#cfe3d5"
                )
            self.canvas.setFocus()
            return
        try:
            response = self.world.command(command)
        except (WorldError, OSError) as error:
            self._show_hint(f"无法使用{label}物品：{error}")
            self.canvas.setFocus()
            return
        self._show_command_result("use_item", response)
        self._refresh_after_command()
        self.canvas.setFocus()

    def _toggle_rest(self) -> None:
        """Ask the server to rest or stop resting; it decides whether allowed."""
        if self._game_input_blocked():
            return
        target = not bool(getattr(self.world, "resting", False))
        command = {"action": "rest", "resting": target}
        if self.session is not None:
            try:
                self.session.queue_command(command)
            except (RuntimeError, ValueError) as error:
                self._show_hint(f"无法休息：{error}")
            else:
                self._show_hint(
                    "正在请求开始休息…" if target else "正在请求停止休息…",
                    color="#cfe3d5",
                )
            self.canvas.setFocus()
            return
        try:
            response = self.world.command(command)
        except (WorldError, OSError) as error:
            self._show_hint(f"无法休息：{error}")
            self.canvas.setFocus()
            return
        self._show_command_result("rest", response)
        self._refresh_after_command()
        self.canvas.setFocus()

    def _toggle_sleep(self) -> None:
        """Ask the server to sleep or wake; sleep is allowed anywhere."""
        if self._game_input_blocked():
            return
        target = not bool(getattr(self.world, "sleeping", False))
        command = {"action": "sleep", "sleeping": target}
        if self.session is not None:
            try:
                self.session.queue_command(command)
            except (RuntimeError, ValueError) as error:
                self._show_hint(f"无法睡眠：{error}")
            else:
                self._sleep_command_target = target
                self._show_hint(
                    "正在请求开始睡眠…" if target else "正在请求醒来…",
                    color="#cfe3d5",
                )
            self.canvas.setFocus()
            return
        try:
            response = self.world.command(command)
        except (WorldError, OSError) as error:
            if target is False:
                self._show_hint(f"还不能醒来：{error}")
            else:
                self._show_hint(f"无法睡眠：{error}")
            self.canvas.setFocus()
            return
        self._show_command_result("sleep", response)
        self._refresh_after_command()
        self.canvas.setFocus()

    def _request_inventory_move(
        self,
        from_container: str,
        from_index: int,
        to_container: str,
        to_index: int,
    ) -> None:
        command = {
            "action": "inventory_move",
            "from": from_container,
            "fromIndex": from_index,
            "to": to_container,
            "toIndex": to_index,
        }
        if self.session is not None:
            try:
                self.session.queue_command(command)
            except (RuntimeError, ValueError) as error:
                self._show_hint(f"无法移动物品：{error}")
            else:
                self._show_hint("正在整理物品…", color="#cfe3d5")
            return
        try:
            response = self.world.command(command)
        except (WorldError, OSError) as error:
            self._show_hint(f"无法移动物品：{error}")
            self._refresh_inventory_views()
            return
        self._show_command_result("inventory_move", response)
        try:
            self.world.refresh_view(*self.canvas.view_size())
        except (WorldError, OSError) as error:
            self._on_world_error(str(error))
        self._refresh_hud()
        self.canvas.update()

    def _on_inventory_slot_clicked(self, container: str, index: int) -> None:
        hand = _HAND_SIDES_BY_CONTAINER.get(container)
        if hand is not None and 0 <= index < HAND_SIZE and not self._game_input_blocked():
            # Clicking a hand slot makes it that hand's active F/Ctrl+F slot
            # before the usual two-click move/merge/swap flow continues.
            self.selected_hand_slots[hand] = index
            self._refresh_inventory_views()
        inventory = self._world_inventory()
        slots = inventory.get(container) or []
        stack = slots[index] if 0 <= index < len(slots) else None
        if self._inventory_source is None:
            if stack is None:
                self._show_hint("空格子：先点击一个有物品的格子")
            else:
                self._inventory_source = (container, index)
                self._show_hint(
                    f"已选择{self._container_label(container)}第 {index + 1} 格："
                    f"{item_name(stack.get('item'))} ×{stack.get('count', 0)}；"
                    "点击目标格移动/合并/交换"
                )
                self._refresh_inventory_views()
            self.canvas.setFocus()
            return
        from_container, from_index = self._inventory_source
        self._inventory_source = None
        if (from_container, from_index) == (container, index):
            self._show_hint("已取消选择")
            self._refresh_inventory_views()
            self.canvas.setFocus()
            return
        self._refresh_inventory_views()
        self._request_inventory_move(from_container, from_index, container, index)
        self.canvas.setFocus()

    def _select_hand_slot(self, hand: str, index: int) -> None:
        if hand not in _HAND_LABELS or not 0 <= index < HAND_SIZE:
            return
        if self._game_input_blocked():
            return
        self.selected_hand_slots[hand] = index
        self._refresh_inventory_views()
        stack = self._world_inventory()[_HAND_CONTAINERS[hand]][index]
        label = (
            "空"
            if stack is None
            else f"{item_name(stack.get('item'))} ×{stack.get('count', 0)}"
        )
        key = str(index + 1) if hand == "right" else f"Ctrl+{index + 1}"
        self._show_hint(
            f"已选择{_HAND_LABELS[hand]}第 {index + 1} 格（{key}）：{label}"
        )
        self.canvas.setFocus()

    def _toggle_backpack(self) -> None:
        self._set_backpack_open(not self._backpack_open)

    def _set_backpack_open(self, open_: bool) -> None:
        self._backpack_open = bool(open_)
        self.backpack_panel.setVisible(self._backpack_open)
        if self._backpack_open:
            self._position_backpack_panel()
            self.backpack_panel.raise_()
        self.canvas.setFocus()

    def _refresh_hud(self) -> None:
        world = self.world
        actor = world.self_actor
        px = actor.x if actor is not None else 0
        py = actor.y if actor is not None else 0
        cx, cy = px // CHUNK_SIZE, py // CHUNK_SIZE
        shown_seed = world.seed if len(world.seed) <= 24 else world.seed[:21] + "…"
        self.seed_label.setText(f"种子  {shown_seed}")
        self.seed_label.setToolTip(world.seed)
        generated = f"已生成 {world.chunk_count} 块"
        if world.last_view_generated > 0:
            generated += f"   ·   新增 {world.last_view_generated}"
        stats = (
            f"位置  ({px}, {py})   ·   角色 {world.actor_count}   ·   "
            f"区块  ({cx}, {cy})   ·   {generated}"
        )
        if self.session is not None and self.session.status:
            stats += f"   ·   网络：{self.session.status}"
        self.stats_label.setText(stats)
        path_text = self._display_save_path()
        if len(path_text) > 44:
            path_text = "…" + path_text[-43:]
        self.path_label.setText(f"服务端存档  {path_text}")
        self.path_label.setToolTip(str(world.save_path))
        shown_name = world.name if len(world.name) <= 24 else world.name[:23] + "…"
        self.brand_label.setText(shown_name)
        self.brand_label.setToolTip(world.name)
        actor_name = actor.name if actor is not None else world.name
        self.setWindowTitle(f"{WINDOW_TITLE} · {world.name} · {actor_name}")
        self._known_revision = world.revision
        self._refresh_inventory_views()
        self._refresh_chat()
        self._refresh_solar()
        self._refresh_body_panel()

    def _refresh_solar(self) -> None:
        """Refresh the top-bar local solar chip and canvas tint from its clock."""
        solar = self._solar_clock.now(getattr(self.world, "solar", None))
        had_solar = not self.solar_label.isHidden()
        if solar is None:
            if had_solar:
                self.solar_label.setText("")
                self.solar_label.setVisible(False)
                self.canvas.update()
            return
        period_text = SOLAR_PERIOD_LABELS.get(solar.period, solar.period)
        self.solar_label.setText(f"太阳时 {solar.local_clock} · {period_text}")
        self.solar_label.setAccessibleName(
            f"本地太阳时 {solar.local_clock}，{period_text}，"
            f"纬度 {solar.latitude_degrees:.1f}°，昼长 {solar.day_length_hours:.1f} 小时"
        )
        self.solar_label.setToolTip(solar_chip_tooltip(solar))
        self.solar_label.setVisible(True)
        self.canvas.update()

    def _refresh_body_panel(self) -> None:
        panel = getattr(self, "body_panel", None)
        if panel is None:
            return
        panel.set_body(
            getattr(self.world, "body", None),
            bool(getattr(self.world, "resting", False)),
            bool(getattr(self.world, "sleeping", False)),
            getattr(self.world, "sleep_quality", None),
            sleep_elapsed=getattr(self.world, "sleep_elapsed", 0.0),
            sleep_can_wake=getattr(self.world, "sleep_can_wake", None),
        )
        panel.set_expanded(self._body_panel_open)
        self._position_body_panel()

    def _position_body_panel(self) -> None:
        panel = getattr(self, "body_panel", None)
        if panel is None:
            return
        panel.adjustSize()
        panel.move(12, 12)
        panel.raise_()

    def _toggle_body_panel(self) -> None:
        if self._game_input_blocked():
            return
        self._set_body_panel_open(not self._body_panel_open)
        self.canvas.setFocus()

    def _set_body_panel_open(self, open_: bool) -> None:
        self._body_panel_open = bool(open_)
        panel = getattr(self, "body_panel", None)
        if panel is not None:
            panel.set_expanded(self._body_panel_open)
            self._position_body_panel()

    def _poll_world(self) -> None:
        try:
            self.world.refresh_view(*self.canvas.view_size())
        except (WorldError, OSError) as error:
            message = account_error_text(error)
            self._show_chat_status(
                f"聊天连接失败：{message}",
                error=True,
                source="connection",
            )
            self._poll_timer.stop()
            self.connectionLost.emit(message)
            return
        revision = self.world.revision
        if revision != self._known_revision:
            self._known_revision = revision
            self._refresh_hud()
            self.canvas.update()
        speech = self._speech_signature()
        if speech != self._speech_signature_value:
            self._speech_signature_value = speech
            self.canvas.update()
        self._refresh_chat()
        if self._chat_status_source == "connection":
            self._show_chat_status("")

    def _pump_session(self) -> None:
        """Apply background network results without blocking the UI thread."""
        session = self.session
        if session is None:
            return
        changed = session.pump()
        status = session.status
        if status != self._last_session_status:
            self._last_session_status = status
            changed = True
            if status:
                self._show_chat_status(f"聊天连接：{status}", source="session")
            elif self._chat_status_source == "session":
                self._show_chat_status("")
        if changed:
            self._refresh_hud()
            self._speech_signature_value = self._speech_signature()
            self.canvas.update()
        self._refresh_chat()

    def _request_session_view(self) -> None:
        if self.session is not None:
            self.session.request_view()

    def _speech_signature(self) -> tuple[tuple[str, str], ...]:
        entries: list[tuple[str, str]] = []
        for actor in getattr(self.world, "actors", ()):
            speech = self.world.speech_for(actor.actor_id)
            if speech:
                entries.append((actor.actor_id, speech))
        entries.sort()
        return tuple(entries)

    def _on_movement_blocked(self, message: str) -> None:
        self._show_hint(message)

    def _restore_hint(self) -> None:
        self._hint_timer.stop()
        self.hint_label.setText(HINT_TEXT)
        self.hint_label.setStyleSheet("")

    def _on_world_error(self, message: str) -> None:
        print(f"[adventure] {message}", file=sys.stderr)
        self.path_label.setText(f"存档错误：{message}")
        self._show_chat_status(
            f"聊天连接失败：{message}",
            error=True,
            source="connection",
        )

    # -------------------------------------------------------------- local map UI

    def _toggle_map(self) -> None:
        if self.map_window is not None and self.map_window.isVisible():
            self.map_window.close()
            return
        self._open_map()

    def _open_map(self) -> None:
        if self.map_window is not None:
            self.map_window.show()
            self.map_window.raise_()
            self.map_window.activateWindow()
            return
        map_window = MapWindow(self.world, self.canvas, self)
        map_window.closed.connect(self._on_map_closed)
        self.map_window = map_window
        # Opening the map moves focus away from the canvas; drop any held
        # movement state so the player does not keep walking behind the map.
        self.canvas._held_move_keys.clear()
        self.canvas._move_repeat_timer.stop()
        map_window.show()
        map_window.raise_()
        map_window.activateWindow()

    def _on_map_closed(self) -> None:
        self.map_window = None
        QTimer.singleShot(0, self._restore_focus_after_map)

    def _restore_focus_after_map(self) -> None:
        if self.map_window is None and self.isVisible():
            self.activateWindow()
            self.canvas.setFocus()

    def _logout_account(self) -> None:
        if self._account_logged_out or not getattr(self.world, "account_name", None):
            return
        try:
            self.world.logout_account()
        except (WorldError, OSError) as error:
            QMessageBox.warning(self, "退出角色失败", account_error_text(error))
            return
        self._account_logged_out = True
        self.accountLoggedOut.emit()
        self.close()

    # -------------------------------------------------------------- ecology debug UI

    def _position_ecology_debug_panel(self) -> None:
        panel = getattr(self, "ecology_debug_panel", None)
        if panel is None:
            return
        panel.adjustSize()
        x = max(8, self.canvas.width() - panel.width() - 12)
        panel.move(x, 12)
        if panel.isVisible():
            panel.raise_()

    def _toggle_ecology_debug(self) -> None:
        panel = self.ecology_debug_panel
        if panel.isVisible():
            panel.stop()
            return
        self._position_ecology_debug_panel()
        panel.start()
        self._position_ecology_debug_panel()

    def _show_help(self) -> None:
        QMessageBox.information(
            self,
            "操作说明",
            "方向键或 WASD：移动一格；按住可连续移动，同时按住两个方向可斜向移动\n"
            "Enter：打开附近公开聊天对话框；输入文字后 Enter 发送（发送后保留输入框，可继续输入），Esc 关闭并返回游戏\n"
            "  输入框有焦点时，字母、数字、E、F、R、H、M 等会正常输入文字，Ctrl+R 等快捷键不会触发游戏动作\n"
            "E：采集身边一个目标（花簇、树莓或枯枝），附近有干净水域时可饮水；从当前格开始再检查相邻 8 格\n"
            "Tab 或 I：打开/关闭 27 格背包\n"
            "1 / 2 / 3：选择右手第 1-3 格；Ctrl+1 / Ctrl+2 / Ctrl+3：选择左手第 1-3 格\n"
            "F：使用当前右手格；Ctrl+F：使用当前左手格（吃树莓/花簇，或用 3 根枯枝点燃篝火）\n"
            "R：在篝火旁开始/停止休息（休息不是睡眠）；附近没有篝火时服务端会拒绝并在底部提示\n"
            "Ctrl+R 睡眠：随处可睡，至少睡满 4 游戏小时（4 分钟）后可按 Ctrl+R 醒来；"
            "睡满前无法醒来，移动、采集、使用物品、休息也会被拒绝；"
            "睡满后这些动作会先自动醒来；开始睡眠会停止休息；质量显示在左上角\n"
            "睡眠恢复：正常睡眠恢复精力的效果很强（约每游戏小时 30 × 睡眠质量，不受健康拖累）；"
            "精力不足时别只靠篝火休息\n"
            "H：展开/收起左上角身体状态（水分、饱食、体温 °C、精力、精神及流感等状况；不显示隐藏生命）\n"
            "点击物品格：先点来源格再点目标格，整堆移动（可在右手、左手、背包间互移）；同物品合并到堆叠上限，不同物品交换\n"
            f"M：打开/关闭本地地图（以玩家为中心显示 {MAP_VIEW_MAX_WIDTH}×{MAP_VIEW_MAX_HEIGHT} 格，"
            "地图窗口内按 M 或 Esc 关闭，并会自动刷新）\n"
            "F3：打开/关闭生态调试只读浮层（仅打开时约每秒刷新，关闭即停；不抢焦点）\n"
            "C：显示/隐藏区块边界与区块坐标（键盘快捷键）\n"
            "F1 或“?”：操作说明\n\n"
            "本机多人：在世界管理界面点击“添加玩家”打开另一个客户端，每个客户端会领取一个人类角色。\n"
            "远程账号：在世界管理界面点击“加入远程世界”，填写地址、昵称和密码登录；首次注册还需要加入码。\n"
            "退出角色：账号角色可使用顶栏“退出角色”立即隐藏角色并吊销登录凭据；直接关闭窗口只会释放控制器。\n"
            "AI 角色：在 DSH 对话里让 AI 加入；AI 会用 adventure_* 工具读取地图、移动、采集和整理物品栏。\n"
            "所有角色都不能站在同一格；被其他角色挡住时底部会短暂提示。\n"
            "每次移动、采集、整理物品栏、AI 行动或新生成区块后，服务端都会自动保存。\n"
            "关闭所有客户端后，管理界面会停止本地服务端。",
        )
        self.canvas.setFocus()

    def keyPressEvent(self, event) -> None:  # noqa: N802 - Qt API name
        if event.key() == Qt.Key.Key_Escape and self._chat_active:
            event.accept()
            self._cancel_chat_input()
            return
        if event.key() == Qt.Key.Key_Escape and self.map_window is not None:
            event.accept()
            self.map_window.close()
            return
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            if event.modifiers() == Qt.KeyboardModifier.NoModifier:
                event.accept()
                if self._chat_active:
                    self._submit_chat()
                else:
                    self._focus_chat_input()
                return
        super().keyPressEvent(event)

    def showEvent(self, event) -> None:  # noqa: N802 - Qt API name
        super().showEvent(event)
        self._position_backpack_panel()
        self._position_chat_panel()
        self._position_ecology_debug_panel()
        self._position_body_panel()
        QTimer.singleShot(0, self.canvas.setFocus)
        QTimer.singleShot(0, self._position_backpack_panel)
        QTimer.singleShot(0, self._position_chat_panel)
        QTimer.singleShot(0, self._position_ecology_debug_panel)
        QTimer.singleShot(0, self._position_body_panel)

    def resizeEvent(self, event) -> None:  # noqa: N802 - Qt API name
        super().resizeEvent(event)
        if hasattr(self, "backpack_panel"):
            self._position_backpack_panel()
        if hasattr(self, "chat_panel"):
            self._position_chat_panel()
        self._position_ecology_debug_panel()
        self._position_body_panel()

    def closeEvent(self, event) -> None:  # noqa: N802 - Qt API name
        if hasattr(self, "ecology_debug_panel"):
            self.ecology_debug_panel.stop()
        if self.map_window is not None:
            self.map_window.close()
        for timer in (
            self._poll_timer,
            self._session_pump_timer,
            self._session_view_timer,
            self._solar_timer,
        ):
            if timer is not None:
                timer.stop()
        self.canvas._reset_motions()
        if self.session is not None:
            self.session.stop()
        # Normal window close only releases the runtime controller; it must
        # NOT call account logout, so the server can hide the character after
        # the presence grace period instead of revoking the resume token.
        release = getattr(self.world, "release_controller", None)
        if callable(release):
            try:
                release()
            except (WorldError, OSError):
                pass
        super().closeEvent(event)
