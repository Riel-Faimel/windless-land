"""Modern PySide6 desktop view for the adventure world-generation prototype."""

from __future__ import annotations

import math
import sys
import time
from pathlib import Path

from PySide6.QtCore import QPointF, QRect, QRectF, QSize, Qt, QTimer, Signal
from PySide6.QtGui import (
    QAction,
    QBrush,
    QColor,
    QFont,
    QFontDatabase,
    QFontMetrics,
    QIcon,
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
    QFrame,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QMainWindow,
    QMessageBox,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from .world import CHUNK_SIZE, EMPTY_VARIANTS, World, WorldError, random_seed

CELL_SIZE = 30
WINDOW_TITLE = "世界生成原型"
HINT_TEXT = "方向键 移动   ·   C 区块边界   ·   Ctrl+N 新世界   ·   F1 帮助"
WALK_ANIM_BASE_SECONDS = 0.12
WALK_ANIM_SECONDS_PER_CELL = 0.035
WALK_ANIM_MAX_SECONDS = 0.55
WALK_ANIM_HOLD_SECONDS = 0.05
WALK_ANIM_FADE_IN_SECONDS = 0.03
WALK_ANIM_FADE_OUT_SECONDS = 0.06
WALK_ANIM_CYCLE_RADIANS_PER_SECOND = 2.0 * math.pi * 4.2
WALK_ANIM_FRAME_MS = 16

CANVAS_BACKGROUND = QColor("#07100b")
TILE_PALETTE = {
    0: (QColor("#356046"), QColor("#315940")),
    1: (QColor("#3a6649"), QColor("#355e43")),
    2: (QColor("#3f6a4a"), QColor("#395f42")),
    3: (QColor("#446e4a"), QColor("#3d6442")),
}
CHUNK_LINE_COLOR = QColor(170, 220, 190, 55)
CHUNK_LABEL_BACKGROUND = QColor(7, 14, 10, 190)
CHUNK_LABEL_BORDER = QColor(170, 220, 190, 55)
CHUNK_LABEL_TEXT = QColor(188, 220, 198, 230)

DIRECTIONS = {
    Qt.Key.Key_Left: (-1, 0),
    Qt.Key.Key_Right: (1, 0),
    Qt.Key.Key_Up: (0, -1),
    Qt.Key.Key_Down: (0, 1),
}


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


class _ActorMotion:
    """Visual-only position and walk timeline for one actor.

    World state changes immediately; this helper only smooths what the canvas
    draws. The camera follows the human's visual position, and the companion is
    drawn relative to that same visual camera.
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

    def retarget(self, x: int, y: int, now: float) -> None:
        target_x, target_y = float(x), float(y)
        if target_x == self.target_x and target_y == self.target_y:
            return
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

        self.duration = min(
            WALK_ANIM_MAX_SECONDS,
            WALK_ANIM_BASE_SECONDS + WALK_ANIM_SECONDS_PER_CELL * distance,
        )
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
    movementBlocked = Signal()

    def __init__(self, world: World, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.world = world
        self.show_chunk_borders = False
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setMinimumSize(CELL_SIZE * 20, CELL_SIZE * 12)
        self.setAttribute(Qt.WidgetAttribute.WA_OpaquePaintEvent, True)

        self._tile_scale = max(1, math.ceil(self.devicePixelRatioF()))
        self._tile_pixmaps = self._build_tile_pixmaps()
        self._chunk_label_font = QFontDatabase.systemFont(QFontDatabase.SystemFont.FixedFont)
        self._chunk_label_font.setPixelSize(11)
        self._name_font = QFont("Microsoft YaHei UI", 8)
        self._bubble_name_font = QFont("Microsoft YaHei UI", 8)
        self._bubble_name_font.setBold(True)
        self._bubble_font = QFont("Microsoft YaHei UI", 9)

        self._motion_timer = QTimer(self)
        self._motion_timer.setInterval(WALK_ANIM_FRAME_MS)
        self._motion_timer.timeout.connect(self._on_motion_tick)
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
        try:
            self.world.ensure_view(cols, rows)
        except (WorldError, OSError) as error:
            self.worldError.emit(str(error))
        self.update()
        self.worldChanged.emit()

    def set_world(self, world: World) -> None:
        self.world = world
        self._reset_motions()
        self.ensure_view()

    def _reset_motions(self) -> None:
        now = time.monotonic()
        self._human_motion = _ActorMotion(self.world.x, self.world.y, now)
        companion = self.world.companion
        self._companion_motion = (
            _ActorMotion(companion.x, companion.y, now)
            if companion is not None
            else None
        )
        self._motion_timer.stop()

    def _sync_motion_targets(self, now: float) -> None:
        self._human_motion.retarget(self.world.x, self.world.y, now)
        companion = self.world.companion
        if companion is None:
            self._companion_motion = None
        elif self._companion_motion is None:
            self._companion_motion = _ActorMotion(companion.x, companion.y, now)
        else:
            self._companion_motion.retarget(companion.x, companion.y, now)

    def _motion_active(self, now: float) -> bool:
        if self._human_motion.is_animating(now):
            return True
        return (
            self._companion_motion is not None
            and self._companion_motion.is_animating(now)
        )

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

    def keyPressEvent(self, event) -> None:  # noqa: N802 - Qt API name
        if event.key() == Qt.Key.Key_C and event.modifiers() == Qt.KeyboardModifier.NoModifier:
            self.toggle_chunk_borders()
            event.accept()
            return
        direction = DIRECTIONS.get(event.key())
        if direction is None:
            super().keyPressEvent(event)
            return
        cols, rows = self.view_size()
        moved = False
        try:
            moved = self.world.move_player(direction[0], direction[1], view=(cols, rows))
        except (WorldError, OSError) as error:
            self.worldError.emit(str(error))
        if not moved:
            companion = self.world.companion
            target = (self.world.x + direction[0], self.world.y + direction[1])
            if companion is not None and target == (companion.x, companion.y):
                self.movementBlocked.emit()
        self.update()
        self.worldChanged.emit()
        event.accept()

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
        pixmaps: dict[int, QPixmap] = {}
        scale = self._tile_scale
        for variant in range(EMPTY_VARIANTS):
            pixmap = QPixmap(CELL_SIZE * scale, CELL_SIZE * scale)
            pixmap.fill(Qt.GlobalColor.transparent)
            painter = QPainter(pixmap)
            painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
            painter.scale(scale, scale)
            self._paint_tile(painter, variant)
            painter.end()
            pixmaps[variant] = pixmap
        return pixmaps

    def _paint_tile(self, painter: QPainter, variant: int) -> None:
        rect = QRectF(0, 0, CELL_SIZE, CELL_SIZE)
        top_color, bottom_color = TILE_PALETTE.get(variant, TILE_PALETTE[0])
        gradient = QLinearGradient(0, 0, 0, CELL_SIZE)
        gradient.setColorAt(0.0, top_color)
        gradient.setColorAt(1.0, bottom_color)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QBrush(gradient))
        painter.drawRect(rect)

        if variant == 0:
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(18, 37, 25, 58))
            painter.drawEllipse(QPointF(9.5, 20.0), 1.2, 0.9)
            painter.drawEllipse(QPointF(20.0, 11.5), 0.9, 0.7)
            painter.drawEllipse(QPointF(15.8, 24.0), 0.7, 0.5)
        elif variant == 1:
            self._draw_grass_blade(painter, 10.0, 22.4, 8.6, 18.2, 10.6, 14.8)
            self._draw_grass_blade(painter, 14.6, 22.6, 14.4, 19.2, 16.0, 16.8)
        elif variant == 2:
            painter.setPen(QPen(QColor(105, 137, 96, 130), 1.0, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
            painter.drawLine(QPointF(18.5, 22.5), QPointF(18.5, 17.2))
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(217, 216, 176, 185))
            for dx, dy in ((0.0, -1.9), (-1.8, -0.6), (-1.1, 1.5), (1.1, 1.5), (1.8, -0.6)):
                painter.drawEllipse(QPointF(18.5 + dx, 16.4 + dy), 1.0, 1.0)
            painter.setBrush(QColor(241, 199, 106, 225))
            painter.drawEllipse(QPointF(18.5, 16.4), 1.05, 1.05)
        else:
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(17, 32, 22, 75))
            painter.drawEllipse(QPointF(19.0, 20.9), 3.5, 2.0)
            painter.setBrush(QColor(127, 132, 113, 225))
            painter.drawEllipse(QPointF(18.7, 20.3), 3.1, 2.2)
            painter.setBrush(QColor(171, 176, 153, 165))
            painter.drawEllipse(QPointF(17.8, 19.5), 1.1, 0.7)
            self._draw_grass_blade(painter, 9.2, 22.0, 8.3, 18.0, 10.2, 15.2)

    @staticmethod
    def _draw_grass_blade(
        painter: QPainter,
        x0: float,
        y0: float,
        cx: float,
        cy: float,
        x1: float,
        y1: float,
    ) -> None:
        path = QPainterPath(QPointF(x0, y0))
        path.quadTo(QPointF(cx, cy), QPointF(x1, y1))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.setPen(QPen(QColor(137, 174, 122, 130), 1.15, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
        painter.drawPath(path)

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

    def _draw_companion_ui(
        self,
        painter: QPainter,
        cols: int,
        rows: int,
        offset_x: int,
        offset_y: int,
        grid_rect: QRectF,
        player_screen_x: int,
        player_screen_y: int,
        camera_x: float,
        camera_y: float,
        companion_x: float,
        companion_y: float,
        walk_phase: float,
        walk_amount: float,
    ) -> None:
        companion = self.world.companion
        if companion is None:
            return
        screen_x = companion_x - camera_x
        screen_y = companion_y - camera_y
        center_x = offset_x + (screen_x + 0.5) * CELL_SIZE
        center_y = offset_y + (screen_y + 0.5) * CELL_SIZE
        speech = self.world.active_companion_speech()
        human_dx = player_screen_x - screen_x
        human_dy = player_screen_y - screen_y
        human_close = abs(human_dx) <= 3 and abs(human_dy) <= 2

        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        if 0 <= screen_x < cols and 0 <= screen_y < rows:
            self._draw_companion_token(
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
                    companion.name,
                    speech,
                    prefer_below=human_close and human_dy < 0,
                )
            else:
                self._draw_name_tag(
                    painter,
                    center_x,
                    center_y,
                    grid_rect,
                    companion.name,
                    prefer_above=human_close and human_dy > 0,
                )
        else:
            margin = 24.0
            marker_x = max(grid_rect.left() + margin, min(center_x, grid_rect.right() - margin))
            marker_y = max(grid_rect.top() + margin, min(center_y, grid_rect.bottom() - margin))
            if speech:
                self._draw_speech_bubble(painter, marker_x, marker_y, grid_rect, companion.name, speech)
            else:
                self._draw_edge_marker(painter, marker_x, marker_y, grid_rect, companion.name)
        painter.restore()

    def _draw_companion_token(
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

    def paintEvent(self, event) -> None:  # noqa: N802 - Qt API name
        now = time.monotonic()
        self._sync_motion_targets(now)
        motion_active = self._motion_active(now)
        if motion_active:
            if not self._motion_timer.isActive():
                self._motion_timer.start()
        elif self._motion_timer.isActive():
            self._motion_timer.stop()

        painter = QPainter(self)
        painter.fillRect(self.rect(), CANVAS_BACKGROUND)
        cols, rows, offset_x, offset_y = self.grid_metrics()
        grid_rect = QRectF(offset_x, offset_y, cols * CELL_SIZE, rows * CELL_SIZE)

        human_x, human_y = self._human_motion.position(now)
        camera_x = human_x - cols // 2
        camera_y = human_y - rows // 2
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

        walk_phase = (now * WALK_ANIM_CYCLE_RADIANS_PER_SECOND) % (2.0 * math.pi)
        self._draw_player(
            painter,
            player_center_x,
            player_center_y,
            walk_phase=walk_phase,
            walk_amount=self._human_motion.walk_amount(now),
            walk_direction=(
                self._human_motion.direction_x,
                self._human_motion.direction_y,
            ),
        )
        if self.world.companion is not None and self._companion_motion is not None:
            companion_x, companion_y = self._companion_motion.position(now)
            self._draw_companion_ui(
                painter,
                cols,
                rows,
                offset_x,
                offset_y,
                grid_rect,
                player_screen_x,
                player_screen_y,
                camera_x,
                camera_y,
                companion_x,
                companion_y,
                walk_phase,
                self._companion_motion.walk_amount(now),
            )
        painter.end()


class MainWindow(QMainWindow):
    def __init__(self, world: World) -> None:
        super().__init__()
        self.world = world
        self._new_world_action: QAction | None = None
        self._quit_action: QAction | None = None
        self._help_action: QAction | None = None
        self._known_revision = world.revision
        self._speech_was_active = world.active_companion_speech() is not None

        central = QWidget(self)
        central.setObjectName("appRoot")
        root = QVBoxLayout(central)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        self.canvas = GameCanvas(world, central)
        self.canvas.worldChanged.connect(self._refresh_hud)
        self.canvas.worldError.connect(self._on_world_error)
        self.canvas.chunkBordersChanged.connect(self._sync_chunk_button)

        root.addWidget(self._build_topbar(central))
        root.addWidget(self.canvas, 1)
        root.addWidget(self._build_bottombar(central))
        self.canvas.movementBlocked.connect(self._on_movement_blocked)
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
        self._poll_timer = QTimer(self)
        self._poll_timer.setInterval(120)
        self._poll_timer.timeout.connect(self._poll_world)
        self._poll_timer.start()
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
        """

    def _build_topbar(self, parent: QWidget) -> QFrame:
        topbar = QFrame(parent)
        topbar.setObjectName("topbar")
        topbar.setFrameShape(QFrame.Shape.NoFrame)
        topbar.setFixedHeight(64)
        layout = QHBoxLayout(topbar)
        layout.setContentsMargins(16, 8, 16, 8)
        layout.setSpacing(10)

        layout.addWidget(LogoWidget(topbar))
        brand = QVBoxLayout()
        brand.setSpacing(0)
        title = QLabel("世界生成原型", topbar)
        title.setObjectName("brand")
        subtitle = QLabel("空地 · 种子驱动区块", topbar)
        subtitle.setObjectName("subtitle")
        brand.addWidget(title)
        brand.addWidget(subtitle)
        layout.addLayout(brand)
        layout.addSpacing(8)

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

        self.chunk_button = QPushButton("区块边界", topbar)
        self.chunk_button.setObjectName("button")
        self.chunk_button.setCheckable(True)
        self.chunk_button.setAccessibleName("显示区块边界")
        self.chunk_button.setToolTip("显示/隐藏区块边界（C）")
        self.chunk_button.setAutoDefault(False)
        self.chunk_button.setDefault(False)
        self.chunk_button.toggled.connect(self.canvas.set_show_chunk_borders)
        self.chunk_button.clicked.connect(self.canvas.setFocus)
        layout.addWidget(self.chunk_button)

        new_button = QPushButton("新世界", topbar)
        new_button.setObjectName("primaryButton")
        new_button.setAccessibleName("新世界")
        new_button.setToolTip("输入种子创建新世界（Ctrl+N）")
        new_button.setAutoDefault(False)
        new_button.setDefault(False)
        new_button.clicked.connect(self._prompt_new_world)
        layout.addWidget(new_button)

        help_button = QPushButton("?")
        help_button.setObjectName("iconButton")
        help_button.setAccessibleName("操作说明")
        help_button.setToolTip("操作说明（F1）")
        help_button.setFixedSize(34, 34)
        help_button.setAutoDefault(False)
        help_button.setDefault(False)
        help_button.clicked.connect(self._show_help)
        layout.addWidget(help_button)
        return topbar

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
        self._new_world_action = QAction(self)
        self._new_world_action.setShortcut(QKeySequence("Ctrl+N"))
        self._new_world_action.triggered.connect(self._prompt_new_world)
        self.addAction(self._new_world_action)

        self._quit_action = QAction(self)
        self._quit_action.setShortcut(QKeySequence("Ctrl+Q"))
        self._quit_action.triggered.connect(self.close)
        self.addAction(self._quit_action)

        self._help_action = QAction(self)
        self._help_action.setShortcut(QKeySequence("F1"))
        self._help_action.triggered.connect(self._show_help)
        self.addAction(self._help_action)

    # -------------------------------------------------------------- state

    def _display_save_path(self) -> str:
        path = self.world.save_path
        try:
            return str(path.resolve().relative_to(Path.cwd().resolve()))
        except ValueError:
            return str(path)

    def _refresh_hud(self) -> None:
        world = self.world
        cx, cy = world.player_chunk
        shown_seed = world.seed if len(world.seed) <= 24 else world.seed[:21] + "…"
        self.seed_label.setText(f"种子  {shown_seed}")
        self.seed_label.setToolTip(world.seed)
        generated = f"已生成 {world.chunk_count} 块"
        if world.last_view_generated > 0:
            generated += f"   ·   新增 {world.last_view_generated}"
        self.stats_label.setText(
            f"位置  ({world.x}, {world.y})   ·   区块  ({cx}, {cy})   ·   {generated}"
        )
        path_text = self._display_save_path()
        if len(path_text) > 44:
            path_text = "…" + path_text[-43:]
        self.path_label.setText(f"自动保存  {path_text}")
        self.path_label.setToolTip(str(world.save_path))
        self.setWindowTitle(f"{WINDOW_TITLE} · 种子 {world.seed}")
        self._known_revision = world.revision

    def _poll_world(self) -> None:
        revision = self.world.revision
        if revision != self._known_revision:
            self._known_revision = revision
            self._refresh_hud()
            self.canvas.update()
        speech_active = self.world.active_companion_speech() is not None
        if speech_active != self._speech_was_active:
            self._speech_was_active = speech_active
            self.canvas.update()

    def _on_movement_blocked(self) -> None:
        self.hint_label.setText("同伴挡住了去路")
        self.hint_label.setStyleSheet("color: #ffd68a;")
        self._hint_timer.start()

    def _restore_hint(self) -> None:
        self._hint_timer.stop()
        self.hint_label.setText(HINT_TEXT)
        self.hint_label.setStyleSheet("")

    def _on_world_error(self, message: str) -> None:
        print(f"[adventure] {message}", file=sys.stderr)
        self.path_label.setText(f"存档错误：{message}")

    def _sync_chunk_button(self, checked: bool) -> None:
        self.chunk_button.blockSignals(True)
        self.chunk_button.setChecked(checked)
        self.chunk_button.blockSignals(False)

    def _set_world(self, world: World) -> None:
        self.world = world
        self._known_revision = world.revision
        self._speech_was_active = world.active_companion_speech() is not None
        self.canvas.set_world(world)
        self.canvas.setFocus()

    def _prompt_new_world(self) -> None:
        seed, accepted = QInputDialog.getText(
            self,
            "新世界",
            "输入种子（留空则随机）：",
            text=random_seed(),
        )
        if not accepted:
            self.canvas.setFocus()
            return
        if seed.strip() == "":
            seed = random_seed()
        if self.world.save_path.exists():
            answer = QMessageBox.question(
                self,
                "覆盖存档",
                f"将覆盖当前存档：\n{self.world.save_path}\n\n继续吗？",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No,
            )
            if answer != QMessageBox.StandardButton.Yes:
                self.canvas.setFocus()
                return
        try:
            world = World.create(seed, self.world.save_path)
        except (WorldError, OSError) as error:
            QMessageBox.critical(self, "无法创建世界", str(error))
            self.canvas.setFocus()
            return
        self._set_world(world)
        self.canvas.setFocus()

    def _show_help(self) -> None:
        QMessageBox.information(
            self,
            "操作说明",
            "方向键：上下左右移动一格\n"
            "C 或顶栏“区块边界”：显示/隐藏区块边界与区块坐标\n"
            "Ctrl+N 或“新世界”：输入种子，创建新世界（会覆盖当前存档）\n"
            "F1 或“?”：操作说明\n\n"
            "AI 同伴：在 DSH 对话里让 AI 加入；AI 会用 adventure_* 工具读取地图、移动和说话。\n"
            "人类和 AI 不能站在同一格；被同伴挡住时底部会短暂提示。\n"
            "每次移动、AI 行动或新生成区块后都会自动保存。",
        )
        self.canvas.setFocus()

    def showEvent(self, event) -> None:  # noqa: N802 - Qt API name
        super().showEvent(event)
        QTimer.singleShot(0, self.canvas.setFocus)

    def closeEvent(self, event) -> None:  # noqa: N802 - Qt API name
        self._poll_timer.stop()
        try:
            self.world.save()
        except (WorldError, OSError) as error:
            print(f"[adventure] could not save on close: {error}", file=sys.stderr)
        super().closeEvent(event)


def run_app(world: World) -> int:
    app = QApplication.instance() or QApplication([])
    app.setApplicationName("Adventure Worldgen")
    apply_dark_theme(app)

    window = MainWindow(world)
    window.show()
    window.raise_()
    window.activateWindow()
    window.canvas.setFocus()

    from .api import GameApiServer

    api_error: Exception | None = None
    try:
        # Resolve through the window so 新世界 also retargets the API to the
        # replacement world instead of leaving it attached to the old save.
        api_server = GameApiServer(lambda: window.world)
        api_server.start()
    except (OSError, ValueError) as error:
        api_error = error
    else:
        app.aboutToQuit.connect(api_server.stop)
    if api_error is not None:
        QTimer.singleShot(0, lambda: QMessageBox.warning(
            window,
            "AI 接口未启动",
            f"无法启动本地 AI 接口：{api_error}",
        ))
    return app.exec()
