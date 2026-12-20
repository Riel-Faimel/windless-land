"""PySide6 desktop view for the adventure world-generation prototype."""

from __future__ import annotations

import sys
from pathlib import Path

from PySide6.QtCore import QRectF, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QAction, QColor, QFont, QKeySequence, QPainter, QPalette, QPen
from PySide6.QtWidgets import (
    QApplication,
    QInputDialog,
    QLabel,
    QMainWindow,
    QMessageBox,
    QVBoxLayout,
    QWidget,
)

from .world import CHUNK_SIZE, World, WorldError, random_seed

CELL_W = 18
CELL_H = 22
WINDOW_TITLE = "世界生成原型"

CANVAS_BACKGROUND = QColor("#08100b")
GROUND_STYLES = {
    0: ("·", QColor("#3c5942")),
    1: (",", QColor("#55704c")),
    2: ("'", QColor("#7b7b4b")),
    3: ("`", QColor("#7d6245")),
}
PLAYER_COLOR = QColor("#ffcc66")
PLAYER_BACKGROUND = QColor(255, 204, 102, 24)
CHUNK_LINE_COLOR = QColor(170, 200, 175, 30)
CHUNK_LABEL_COLOR = QColor(170, 200, 175, 95)

DIRECTIONS = {
    Qt.Key.Key_Left: (-1, 0),
    Qt.Key.Key_Right: (1, 0),
    Qt.Key.Key_Up: (0, -1),
    Qt.Key.Key_Down: (0, 1),
}


def apply_dark_theme(app: QApplication) -> None:
    app.setStyle("Fusion")
    palette = QPalette()
    palette.setColor(QPalette.ColorRole.Window, QColor("#0b120e"))
    palette.setColor(QPalette.ColorRole.WindowText, QColor("#d4dfcf"))
    palette.setColor(QPalette.ColorRole.Base, QColor("#0b120e"))
    palette.setColor(QPalette.ColorRole.AlternateBase, QColor("#111b14"))
    palette.setColor(QPalette.ColorRole.ToolTipBase, QColor("#18251b"))
    palette.setColor(QPalette.ColorRole.ToolTipText, QColor("#e4eee0"))
    palette.setColor(QPalette.ColorRole.Text, QColor("#d4dfcf"))
    palette.setColor(QPalette.ColorRole.Button, QColor("#142017"))
    palette.setColor(QPalette.ColorRole.ButtonText, QColor("#d4dfcf"))
    palette.setColor(QPalette.ColorRole.BrightText, QColor("#ff6b6b"))
    palette.setColor(QPalette.ColorRole.Highlight, QColor("#315c3f"))
    palette.setColor(QPalette.ColorRole.HighlightedText, QColor("#f5fff7"))
    palette.setColor(QPalette.ColorRole.PlaceholderText, QColor("#768676"))
    app.setPalette(palette)


class GameCanvas(QWidget):
    worldChanged = Signal()
    worldError = Signal(str)
    chunkBordersChanged = Signal(bool)

    def __init__(self, world: World, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.world = world
        self.show_chunk_borders = False
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setMinimumSize(CELL_W * 20, CELL_H * 12)
        self.setAttribute(Qt.WidgetAttribute.WA_OpaquePaintEvent, True)

        self._glyph_font = QFont("Consolas")
        self._glyph_font.setPixelSize(15)
        self._label_font = QFont("Consolas")
        self._label_font.setPixelSize(9)
        self._player_font = QFont("Consolas")
        self._player_font.setPixelSize(17)
        self._player_font.setBold(True)

    def sizeHint(self) -> QSize:
        return QSize(CELL_W * 55, CELL_H * 29)

    def view_size(self) -> tuple[int, int]:
        return max(1, self.width() // CELL_W), max(1, self.height() // CELL_H)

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
        self.ensure_view()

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
        try:
            self.world.move_player(direction[0], direction[1], view=(cols, rows))
        except (WorldError, OSError) as error:
            self.worldError.emit(str(error))
        self.update()
        self.worldChanged.emit()
        event.accept()

    def resizeEvent(self, event) -> None:  # noqa: N802 - Qt API name
        super().resizeEvent(event)
        self.ensure_view()

    def showEvent(self, event) -> None:  # noqa: N802 - Qt API name
        super().showEvent(event)
        self.ensure_view()

    def paintEvent(self, event) -> None:  # noqa: N802 - Qt API name
        painter = QPainter(self)
        painter.fillRect(self.rect(), CANVAS_BACKGROUND)
        cols, rows = self.view_size()
        origin_x, origin_y = self.world.view_origin(cols, rows)

        painter.setFont(self._glyph_font)
        for row in range(rows):
            world_y = origin_y + row
            top = row * CELL_H
            for col in range(cols):
                world_x = origin_x + col
                code = self.world.tile_code(world_x, world_y)
                glyph, color = GROUND_STYLES.get(code, ("?", QColor("#888888")))
                painter.setPen(color)
                painter.drawText(
                    QRectF(col * CELL_W, top, CELL_W, CELL_H),
                    Qt.AlignmentFlag.AlignCenter,
                    glyph,
                )

        if self.show_chunk_borders:
            painter.setPen(QPen(CHUNK_LINE_COLOR, 1))
            for world_x in range(origin_x, origin_x + cols + 1):
                if world_x % CHUNK_SIZE == 0:
                    x = (world_x - origin_x) * CELL_W
                    painter.drawLine(x, 0, x, rows * CELL_H)
            for world_y in range(origin_y, origin_y + rows + 1):
                if world_y % CHUNK_SIZE == 0:
                    y = (world_y - origin_y) * CELL_H
                    painter.drawLine(0, y, cols * CELL_W, y)

            painter.setFont(self._label_font)
            painter.setPen(CHUNK_LABEL_COLOR)
            chunk_x0 = origin_x // CHUNK_SIZE
            chunk_y0 = origin_y // CHUNK_SIZE
            chunk_x1 = (origin_x + cols - 1) // CHUNK_SIZE
            chunk_y1 = (origin_y + rows - 1) // CHUNK_SIZE
            for cy in range(chunk_y0, chunk_y1 + 1):
                for cx in range(chunk_x0, chunk_x1 + 1):
                    px = (cx * CHUNK_SIZE - origin_x) * CELL_W
                    py = (cy * CHUNK_SIZE - origin_y) * CELL_H
                    if 0 <= px < cols * CELL_W and 0 <= py < rows * CELL_H:
                        painter.drawText(px + 4, py + 12, f"{cx},{cy}")

        player_screen_x, player_screen_y = cols // 2, rows // 2
        painter.fillRect(
            QRectF(player_screen_x * CELL_W, player_screen_y * CELL_H, CELL_W, CELL_H),
            PLAYER_BACKGROUND,
        )
        painter.setFont(self._player_font)
        painter.setPen(PLAYER_COLOR)
        painter.drawText(
            QRectF(player_screen_x * CELL_W, player_screen_y * CELL_H, CELL_W, CELL_H),
            Qt.AlignmentFlag.AlignCenter,
            "@",
        )
        painter.end()


class MainWindow(QMainWindow):
    def __init__(self, world: World) -> None:
        super().__init__()
        self.world = world

        central = QWidget(self)
        layout = QVBoxLayout(central)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)

        self.canvas = GameCanvas(world, central)
        self.canvas.worldChanged.connect(self._refresh_hud)
        self.canvas.worldError.connect(self._on_world_error)
        self.canvas.chunkBordersChanged.connect(self._sync_chunk_action)
        layout.addWidget(self.canvas, 1)

        self.stats_label = QLabel(central)
        self.stats_label.setObjectName("stats")
        self.stats_label.setTextFormat(Qt.TextFormat.PlainText)
        layout.addWidget(self.stats_label)

        self.hint_label = QLabel(central)
        self.hint_label.setObjectName("hint")
        self.hint_label.setTextFormat(Qt.TextFormat.PlainText)
        layout.addWidget(self.hint_label)

        central.setStyleSheet(
            "QLabel#stats { color: #d6e2d0; background: #0e1711; "
            "padding: 8px 12px 2px 12px; "
            "font-family: 'Cascadia Mono', 'Consolas', 'Microsoft YaHei UI'; font-size: 10pt; }"
            "QLabel#hint { color: #7f9482; background: #0e1711; "
            "padding: 2px 12px 8px 12px; "
            "font-family: 'Cascadia Mono', 'Consolas', 'Microsoft YaHei UI'; font-size: 9pt; }"
        )
        self.setCentralWidget(central)
        self.setMinimumSize(640, 480)
        self.resize(1000, 720)

        self._build_menus()
        self._refresh_hud()
        self.canvas.setFocus()

    def _build_menus(self) -> None:
        file_menu = self.menuBar().addMenu("文件")
        new_world_action = QAction("新世界…", self)
        new_world_action.setShortcut(QKeySequence("Ctrl+N"))
        new_world_action.triggered.connect(self._prompt_new_world)
        file_menu.addAction(new_world_action)

        quit_action = QAction("退出", self)
        quit_action.setShortcut(QKeySequence("Ctrl+Q"))
        quit_action.triggered.connect(self.close)
        file_menu.addAction(quit_action)

        view_menu = self.menuBar().addMenu("视图")
        self.chunk_action = QAction("显示区块边界  [C]", self)
        self.chunk_action.setCheckable(True)
        # No QAction shortcut for the single letter C: it would steal the letter
        # from the seed input dialog. The canvas handles C only while focused.
        self.chunk_action.toggled.connect(self.canvas.set_show_chunk_borders)
        view_menu.addAction(self.chunk_action)

        help_menu = self.menuBar().addMenu("帮助")
        help_action = QAction("操作说明", self)
        help_action.setShortcut(QKeySequence("F1"))
        help_action.triggered.connect(self._show_help)
        help_menu.addAction(help_action)

    def _display_save_path(self) -> str:
        path = self.world.save_path
        try:
            return str(path.resolve().relative_to(Path.cwd().resolve()))
        except ValueError:
            return str(path)

    def _refresh_hud(self) -> None:
        world = self.world
        cx, cy = world.player_chunk
        generated = f"已生成 {world.chunk_count} 区块"
        if world.last_view_generated > 0:
            generated += f" · 本次新增 {world.last_view_generated}"
        self.stats_label.setText(
            f"种子 {world.seed}   ·   位置 ({world.x}, {world.y})   ·   "
            f"区块 ({cx}, {cy})   ·   {generated}"
        )
        self.hint_label.setText(
            "方向键 移动   C 区块边界   Ctrl+N 新世界   F1 帮助   ·   "
            f"自动保存: {self._display_save_path()}"
        )
        self.setWindowTitle(f"{WINDOW_TITLE} · 种子 {world.seed}")

    def _on_world_error(self, message: str) -> None:
        print(f"[adventure] {message}", file=sys.stderr)
        self.hint_label.setText(f"存档错误：{message}")

    def _sync_chunk_action(self, checked: bool) -> None:
        self.chunk_action.blockSignals(True)
        self.chunk_action.setChecked(checked)
        self.chunk_action.blockSignals(False)

    def _set_world(self, world: World) -> None:
        self.world = world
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
            "C：显示/隐藏区块边界与区块坐标\n"
            "Ctrl+N：输入种子，创建新世界（会覆盖当前存档）\n"
            "F1：操作说明\n\n"
            "每次移动或新生成区块后都会自动保存。",
        )
        self.canvas.setFocus()

    def showEvent(self, event) -> None:  # noqa: N802 - Qt API name
        super().showEvent(event)
        QTimer.singleShot(0, self.canvas.setFocus)

    def closeEvent(self, event) -> None:  # noqa: N802 - Qt API name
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
    return app.exec()
