"""Minecraft-style world list and process manager for Adventure.

Selecting a world and starting it launches two child processes: the dedicated
world server and the PySide6 client. Closing the client ends that local
server; the manager itself only discovers and organizes saves.
"""

from __future__ import annotations

import sys
import time
from datetime import datetime
from pathlib import Path

from PySide6.QtCore import QRect, QRectF, QSize, Qt, QTimer
from PySide6.QtGui import QAction, QColor, QFont, QFontMetrics, QKeySequence, QPainter, QPen
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QDialog,
    QFrame,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMainWindow,
    QMessageBox,
    QPushButton,
    QStyledItemDelegate,
    QStyle,
    QVBoxLayout,
    QWidget,
)

from .actors import normalize_actor_name
from .api import DEFAULT_SESSION_FILE
from .errors import WorldError
from .paths import application_root
from .processes import GameSessionError, LocalGameSession
from .seeds import normalize_seed
from .ui import LogoWidget, apply_dark_theme, logo_icon
from .world import normalize_world_name
from .world_store import WorldCatalog, WorldSummary

WORLD_ITEM_ROLE = int(Qt.ItemDataRole.UserRole)
LIST_ROW_HEIGHT = 92


def _format_moment(value: str | None, fallback: float) -> str:
    if isinstance(value, str) and value:
        try:
            parsed = datetime.fromisoformat(value)
            if parsed.tzinfo is not None:
                parsed = parsed.astimezone()
            return parsed.strftime("%Y-%m-%d %H:%M")
        except ValueError:
            pass
    if fallback:
        try:
            return datetime.fromtimestamp(fallback).strftime("%Y-%m-%d %H:%M")
        except (OverflowError, OSError, ValueError):
            pass
    return "未知"


def _format_size(byte_count: int) -> str:
    if byte_count < 1024:
        return f"{byte_count} B"
    if byte_count < 1024 * 1024:
        return f"{byte_count / 1024:.0f} KB"
    return f"{byte_count / (1024 * 1024):.1f} MB"


def _display_path(path: str | Path) -> str:
    try:
        return str(Path(path).resolve().relative_to(Path.cwd().resolve()))
    except (ValueError, OSError):
        return str(path)


class WorldListDelegate(QStyledItemDelegate):
    """Draw a world row with a title, seed/position line and play-time line."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._icon = logo_icon(64)
        self._title_font = QFont("Microsoft YaHei UI", 11)
        self._title_font.setWeight(QFont.Weight.DemiBold)
        self._detail_font = QFont("Microsoft YaHei UI", 9)
        self._meta_font = QFont("Microsoft YaHei UI", 8)
        self._title_metrics = QFontMetrics(self._title_font)
        self._detail_metrics = QFontMetrics(self._detail_font)
        self._meta_metrics = QFontMetrics(self._meta_font)

    def sizeHint(self, option, index) -> QSize:
        return QSize(420, LIST_ROW_HEIGHT)

    def paint(self, painter: QPainter, option, index) -> None:
        summary = index.data(WORLD_ITEM_ROLE)
        if not isinstance(summary, WorldSummary):
            super().paint(painter, option, index)
            return
        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)

        selected = bool(option.state & QStyle.StateFlag.State_Selected)
        rect = QRectF(option.rect).adjusted(3, 3, -3, -3)
        if selected:
            painter.setBrush(QColor(27, 53, 40, 245))
            painter.setPen(QPen(QColor(82, 168, 122, 215), 1.2))
        else:
            painter.setBrush(QColor(17, 29, 22, 220))
            painter.setPen(QPen(QColor(38, 59, 46, 200), 1.0))
        painter.drawRoundedRect(rect, 12, 12)

        icon_rect = QRect(int(rect.left()) + 12, int(rect.center().y() - 23), 46, 46)
        self._icon.paint(painter, icon_rect, Qt.AlignmentFlag.AlignCenter)

        left = icon_rect.right() + 12
        width = max(40, int(rect.right() - left - 12))
        title = self._title_metrics.elidedText(
            summary.name,
            Qt.TextElideMode.ElideRight,
            width,
        )
        line_two = (
            f"种子 {summary.seed}   ·   "
            f"{summary.actor_count} 个角色   ·   {summary.chunks} 区块"
            if summary.valid
            else "存档无法读取 · 选中可查看错误"
        )
        line_two = self._detail_metrics.elidedText(
            line_two,
            Qt.TextElideMode.ElideRight,
            width,
        )
        roles = f"   ·   人类 {summary.human_count}   ·   AI {summary.ai_count}"
        line_three = (
            f"最后游玩 {_format_moment(summary.updated_at, summary.modified_at)}{roles}"
            if summary.valid
            else f"文件 {summary.path.name}"
        )
        line_three = self._meta_metrics.elidedText(
            line_three,
            Qt.TextElideMode.ElideRight,
            width,
        )

        painter.setFont(self._title_font)
        painter.setPen(QColor("#f1f7f2") if summary.valid else QColor("#ffb0a6"))
        painter.drawText(
            QRect(left, int(rect.top()) + 10, width, 26),
            Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
            title,
        )
        painter.setFont(self._detail_font)
        painter.setPen(QColor("#a9bdb0") if summary.valid else QColor("#d18e86"))
        painter.drawText(
            QRect(left, int(rect.top()) + 36, width, 20),
            Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
            line_two,
        )
        painter.setFont(self._meta_font)
        painter.setPen(QColor("#72887a") if summary.valid else QColor("#9c716c"))
        painter.drawText(
            QRect(left, int(rect.top()) + 57, width, 18),
            Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
            line_three,
        )
        painter.restore()


class NewWorldDialog(QDialog):
    """Name/seed form for creating a directory-backed world."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("新建世界")
        self.setModal(True)
        self.setMinimumWidth(430)
        self.name_value = ""
        self.seed_value: str | None = None

        title = QLabel("新建世界", self)
        title.setObjectName("dialogTitle")
        hint = QLabel("世界会保存为独立目录；以后可以从世界列表继续。", self)
        hint.setObjectName("dialogHint")
        hint.setWordWrap(True)

        name_label = QLabel("世界名称", self)
        name_label.setObjectName("fieldLabel")
        self.name_edit = QLineEdit("新世界", self)
        self.name_edit.setObjectName("field")
        self.name_edit.setMaxLength(48)
        self.name_edit.setAccessibleName("世界名称")
        self.name_edit.selectAll()

        seed_label = QLabel("种子（留空则随机）", self)
        seed_label.setObjectName("fieldLabel")
        self.seed_edit = QLineEdit(self)
        self.seed_edit.setObjectName("field")
        self.seed_edit.setPlaceholderText("例如 tongtu")
        self.seed_edit.setAccessibleName("世界种子")

        self.error_label = QLabel("", self)
        self.error_label.setObjectName("dialogError")
        self.error_label.setWordWrap(True)
        self.error_label.hide()

        cancel_button = QPushButton("取消", self)
        cancel_button.setObjectName("button")
        cancel_button.clicked.connect(self.reject)
        create_button = QPushButton("创建世界", self)
        create_button.setObjectName("primaryButton")
        create_button.setDefault(True)
        create_button.clicked.connect(self._try_accept)

        buttons = QHBoxLayout()
        buttons.addStretch(1)
        buttons.addWidget(cancel_button)
        buttons.addWidget(create_button)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(26, 22, 26, 22)
        layout.setSpacing(8)
        layout.addWidget(title)
        layout.addWidget(hint)
        layout.addSpacing(12)
        layout.addWidget(name_label)
        layout.addWidget(self.name_edit)
        layout.addSpacing(6)
        layout.addWidget(seed_label)
        layout.addWidget(self.seed_edit)
        layout.addWidget(self.error_label)
        layout.addSpacing(18)
        layout.addLayout(buttons)

        self.name_edit.setFocus()
        self.name_edit.selectAll()

    def _show_error(self, message: str) -> None:
        self.error_label.setText(message)
        self.error_label.show()

    def _try_accept(self) -> None:
        try:
            name = normalize_world_name(self.name_edit.text())
        except ValueError as error:
            self._show_error(str(error))
            self.name_edit.setFocus()
            return
        seed_text = self.seed_edit.text().strip()
        if seed_text:
            try:
                seed = normalize_seed(seed_text)
            except (WorldError, ValueError) as error:
                self._show_error(str(error))
                self.seed_edit.setFocus()
                return
        else:
            seed = None
        self.error_label.hide()
        self.name_value = name
        self.seed_value = seed
        self.accept()


class WorldListWindow(QMainWindow):
    """World list and server/client lifecycle control."""

    def __init__(
        self,
        catalog: WorldCatalog | None = None,
        *,
        session_file: str | Path = DEFAULT_SESSION_FILE,
        root: str | Path | None = None,
        log_dir: str | Path | None = None,
    ) -> None:
        super().__init__()
        self.catalog = catalog or WorldCatalog()
        self.session_file = Path(session_file)
        self.root = Path(root) if root is not None else application_root()
        self.log_dir = Path(log_dir) if log_dir is not None else self.catalog.saves_dir / "logs"
        self._session: LocalGameSession | None = None
        self._active_summary: WorldSummary | None = None
        self._client_exit_seen_at: float | None = None
        self._stopping = False
        self._new_action: QAction | None = None
        self._refresh_action: QAction | None = None

        self.setWindowIcon(logo_icon())
        self.setWindowTitle("冒险世界 · 世界管理")
        self.setMinimumSize(980, 610)
        self.resize(1080, 680)
        self.setStyleSheet(self._stylesheet())

        central = QWidget(self)
        central.setObjectName("managerRoot")
        root_layout = QVBoxLayout(central)
        root_layout.setContentsMargins(0, 0, 0, 0)
        root_layout.setSpacing(0)
        root_layout.addWidget(self._build_header(central))

        body = QWidget(central)
        body_layout = QHBoxLayout(body)
        body_layout.setContentsMargins(22, 18, 22, 12)
        body_layout.setSpacing(18)
        body_layout.addLayout(self._build_list_column(body), 1)
        body_layout.addWidget(self._build_detail_card(body))
        root_layout.addWidget(body, 1)

        self.footer_label = QLabel("", central)
        self.footer_label.setObjectName("path")
        self.footer_label.setTextFormat(Qt.TextFormat.PlainText)
        self.footer_label.setContentsMargins(24, 0, 24, 14)
        root_layout.addWidget(self.footer_label)
        self.setCentralWidget(central)

        self._install_shortcuts()
        self._tick_timer = QTimer(self)
        self._tick_timer.setInterval(250)
        self._tick_timer.timeout.connect(self._tick)
        self._tick_timer.start()
        self.refresh_worlds()
        self.world_list.setFocus()

    # -------------------------------------------------------------- chrome

    @staticmethod
    def _stylesheet() -> str:
        return """
        QWidget#managerRoot { background-color: #0b120e; }
        QFrame#managerHeader {
            background: qlineargradient(x1:0, y1:0, x2:0, y2:1, stop:0 #131e17, stop:1 #0f1813);
            border: none;
            border-bottom: 1px solid #1e2d24;
        }
        QLabel#brand {
            color: #f1f7f2;
            font-family: 'Segoe UI', 'Microsoft YaHei UI';
            font-size: 16pt;
            font-weight: 600;
        }
        QLabel#subtitle {
            color: #7f9585;
            font-family: 'Segoe UI', 'Microsoft YaHei UI';
            font-size: 9pt;
        }
        QLabel#sectionTitle {
            color: #dbe8df;
            font-family: 'Segoe UI', 'Microsoft YaHei UI';
            font-size: 10pt;
            font-weight: 600;
        }
        QLabel#count, QLabel#path, QLabel#detailMeta, QLabel#dialogHint {
            color: #7a9081;
            font-family: 'Segoe UI', 'Microsoft YaHei UI';
            font-size: 8.5pt;
        }
        QLabel#path { font-family: 'Cascadia Mono', 'Consolas'; font-size: 8pt; }
        QLabel#detailTitle, QLabel#dialogTitle {
            color: #f1f7f2;
            font-family: 'Segoe UI', 'Microsoft YaHei UI';
            font-size: 15pt;
            font-weight: 600;
        }
        QLabel#detailSeed {
            color: #ffd992;
            font-family: 'Segoe UI', 'Microsoft YaHei UI';
            font-size: 9.5pt;
        }
        QLabel#detailBody {
            color: #b9cbbf;
            font-family: 'Segoe UI', 'Microsoft YaHei UI';
            font-size: 9.5pt;
        }
        QLabel#detailPath {
            color: #71887a;
            font-family: 'Cascadia Mono', 'Consolas';
            font-size: 8pt;
        }
        QLabel#status {
            font-family: 'Segoe UI', 'Microsoft YaHei UI';
            font-size: 9pt;
        }
        QLabel#empty {
            color: #7d9183;
            font-family: 'Segoe UI', 'Microsoft YaHei UI';
            font-size: 10pt;
            padding: 40px 16px;
        }
        QLabel#fieldLabel {
            color: #9bb1a3;
            font-family: 'Segoe UI', 'Microsoft YaHei UI';
            font-size: 9pt;
        }
        QLabel#dialogError { color: #ff9c91; font-size: 9pt; }
        QLineEdit#field {
            color: #e0ece3;
            background-color: #0d1711;
            border: 1px solid #2a3d30;
            border-radius: 8px;
            padding: 8px 10px;
            selection-background-color: #347c58;
            font-family: 'Segoe UI', 'Microsoft YaHei UI';
            font-size: 10pt;
        }
        QLineEdit#field:focus { border-color: #4d9670; }
        QPushButton#button {
            color: #dbe8df;
            background-color: #1a2820;
            border: 1px solid #2c3e32;
            border-radius: 9px;
            padding: 7px 14px;
            font-family: 'Segoe UI', 'Microsoft YaHei UI';
            font-size: 9.5pt;
        }
        QPushButton#button:hover { background-color: #22362a; border-color: #3a5243; }
        QPushButton#button:pressed { background-color: #16231b; }
        QPushButton#button:disabled { color: #5f7165; background-color: #121c16; border-color: #1e2c22; }
        QPushButton#primaryButton {
            color: #f4fff8;
            background-color: #327150;
            border: 1px solid #3e8560;
            border-radius: 9px;
            padding: 9px 16px;
            font-family: 'Segoe UI', 'Microsoft YaHei UI';
            font-size: 10pt;
            font-weight: 600;
        }
        QPushButton#primaryButton:hover { background-color: #3b805b; border-color: #4a9270; }
        QPushButton#primaryButton:pressed { background-color: #286143; }
        QPushButton#primaryButton:disabled { color: #708779; background-color: #1b2d23; border-color: #263a2d; }
        QPushButton#dangerButton {
            color: #e1a49a;
            background-color: #211715;
            border: 1px solid #4a2c27;
            border-radius: 9px;
            padding: 7px 14px;
            font-family: 'Segoe UI', 'Microsoft YaHei UI';
            font-size: 9.5pt;
        }
        QPushButton#dangerButton:hover { color: #ffd0c7; background-color: #33201d; border-color: #6b3d35; }
        QPushButton#dangerButton:disabled { color: #6b5a56; background-color: #161312; border-color: #2a211f; }
        QFrame#detailCard {
            background-color: #101b14;
            border: 1px solid #213226;
            border-radius: 14px;
        }
        QFrame#divider { background-color: #223428; max-height: 1px; min-height: 1px; border: none; }
        QListWidget#worldList {
            background-color: transparent;
            border: none;
            outline: none;
            padding: 0px;
        }
        QListWidget#worldList::item { padding: 0px; margin: 0px; background: transparent; border: none; }
        QListWidget#worldList::item:selected { background: transparent; }
        QListWidget#worldList QScrollBar:vertical {
            background: transparent;
            width: 8px;
            margin: 2px 0 2px 0;
        }
        QListWidget#worldList QScrollBar::handle:vertical {
            background: #2c4535;
            border-radius: 4px;
            min-height: 30px;
        }
        QListWidget#worldList QScrollBar::add-line:vertical,
        QListWidget#worldList QScrollBar::sub-line:vertical { height: 0px; }
        """
    def _build_header(self, parent: QWidget) -> QFrame:
        header = QFrame(parent)
        header.setObjectName("managerHeader")
        header.setFixedHeight(74)
        layout = QHBoxLayout(header)
        layout.setContentsMargins(24, 10, 24, 10)
        layout.setSpacing(12)
        layout.addWidget(LogoWidget(header))

        brand = QVBoxLayout()
        brand.setSpacing(0)
        title = QLabel("冒险世界", header)
        title.setObjectName("brand")
        subtitle = QLabel("世界管理界面 · 选中世界后按“启动世界”拉起服务端与客户端", header)
        subtitle.setObjectName("subtitle")
        brand.addWidget(title)
        brand.addWidget(subtitle)
        layout.addLayout(brand)
        layout.addStretch(1)

        self.refresh_button = QPushButton("刷新", header)
        self.refresh_button.setObjectName("button")
        self.refresh_button.setAccessibleName("刷新世界列表")
        self.refresh_button.setToolTip("重新读取世界列表（F5）")
        self.refresh_button.setAutoDefault(False)
        self.refresh_button.clicked.connect(lambda: self.refresh_worlds())
        layout.addWidget(self.refresh_button)

        self.new_button = QPushButton("新建世界", header)
        self.new_button.setObjectName("primaryButton")
        self.new_button.setAccessibleName("新建世界")
        self.new_button.setAutoDefault(False)
        self.new_button.clicked.connect(self._new_world)
        layout.addWidget(self.new_button)
        return header

    def _build_list_column(self, parent: QWidget) -> QVBoxLayout:
        column = QVBoxLayout()
        column.setSpacing(8)
        heading = QHBoxLayout()
        title = QLabel("已保存的世界", parent)
        title.setObjectName("sectionTitle")
        heading.addWidget(title)
        heading.addStretch(1)
        self.count_label = QLabel("", parent)
        self.count_label.setObjectName("count")
        heading.addWidget(self.count_label)
        column.addLayout(heading)

        self.world_list = QListWidget(parent)
        self.world_list.setObjectName("worldList")
        self.world_list.setAccessibleName("世界列表")
        self.world_list.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.world_list.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        self.world_list.setItemDelegate(WorldListDelegate(self.world_list))
        self.world_list.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.world_list.currentItemChanged.connect(self._on_selection_changed)
        self.world_list.itemDoubleClicked.connect(lambda _item: self._start_selected())
        column.addWidget(self.world_list, 1)

        self.empty_label = QLabel(
            "还没有世界。\n点击右上角“新建世界”创建一个吧。",
            parent,
        )
        self.empty_label.setObjectName("empty")
        self.empty_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.empty_label.hide()
        column.addWidget(self.empty_label, 1)
        return column

    def _build_detail_card(self, parent: QWidget) -> QFrame:
        card = QFrame(parent)
        card.setObjectName("detailCard")
        card.setFixedWidth(365)
        layout = QVBoxLayout(card)
        layout.setContentsMargins(24, 24, 24, 22)
        layout.setSpacing(8)

        self.detail_title = QLabel("选择一个世界", card)
        self.detail_title.setObjectName("detailTitle")
        self.detail_title.setWordWrap(True)
        self.detail_seed = QLabel("", card)
        self.detail_seed.setObjectName("detailSeed")
        self.detail_seed.setTextFormat(Qt.TextFormat.PlainText)
        self.detail_body = QLabel("", card)
        self.detail_body.setObjectName("detailBody")
        self.detail_body.setWordWrap(True)
        self.detail_body.setTextFormat(Qt.TextFormat.PlainText)
        self.detail_path = QLabel("", card)
        self.detail_path.setObjectName("detailPath")
        self.detail_path.setWordWrap(True)
        self.detail_path.setTextFormat(Qt.TextFormat.PlainText)
        self.detail_path.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)

        layout.addWidget(self.detail_title)
        layout.addWidget(self.detail_seed)
        layout.addSpacing(8)
        divider = QFrame(card)
        divider.setObjectName("divider")
        layout.addWidget(divider)
        layout.addWidget(self.detail_body)
        layout.addStretch(1)
        layout.addWidget(self.detail_path)

        self.status_label = QLabel("", card)
        self.status_label.setObjectName("status")
        self.status_label.setWordWrap(True)
        layout.addSpacing(4)
        layout.addWidget(self.status_label)

        self.start_button = QPushButton("启动世界", card)
        self.start_button.setObjectName("primaryButton")
        self.start_button.setAccessibleName("启动选中世界")
        self.start_button.setToolTip("启动该世界的服务端，再启动客户端窗口")
        self.start_button.setAutoDefault(False)
        self.start_button.clicked.connect(self._start_selected)
        layout.addWidget(self.start_button)

        self.stop_button = QPushButton("停止世界", card)
        self.stop_button.setObjectName("button")
        self.stop_button.setAccessibleName("停止运行中的世界")
        self.stop_button.setToolTip("停止所有客户端和服务端")
        self.stop_button.setAutoDefault(False)
        self.stop_button.clicked.connect(self._stop_session)
        self.stop_button.hide()
        layout.addWidget(self.stop_button)

        self.add_player_button = QPushButton("添加玩家", card)
        self.add_player_button.setObjectName("button")
        self.add_player_button.setAccessibleName("添加本机玩家")
        self.add_player_button.setToolTip("打开另一个本机客户端窗口并领取一个新角色")
        self.add_player_button.setAutoDefault(False)
        self.add_player_button.clicked.connect(self._add_player)
        self.add_player_button.hide()
        layout.addWidget(self.add_player_button)

        self.delete_button = QPushButton("删除世界", card)
        self.delete_button.setObjectName("dangerButton")
        self.delete_button.setAccessibleName("删除选中世界")
        self.delete_button.setAutoDefault(False)
        self.delete_button.clicked.connect(self._delete_selected)
        layout.addWidget(self.delete_button)
        return card

    def _install_shortcuts(self) -> None:
        self._new_action = QAction(self)
        self._new_action.setShortcut(QKeySequence("Ctrl+N"))
        self._new_action.triggered.connect(self._new_world)
        self.addAction(self._new_action)

        self._refresh_action = QAction(self)
        self._refresh_action.setShortcut(QKeySequence("F5"))
        self._refresh_action.triggered.connect(lambda: self.refresh_worlds())
        self.addAction(self._refresh_action)

    # -------------------------------------------------------------- data

    def selected_summary(self) -> WorldSummary | None:
        item = self.world_list.currentItem()
        if item is None:
            return None
        summary = item.data(WORLD_ITEM_ROLE)
        return summary if isinstance(summary, WorldSummary) else None

    def refresh_worlds(self, select_id: str | None = None) -> None:
        if select_id is None:
            selected = self.selected_summary()
            if selected is not None:
                select_id = selected.id
        summaries = self.catalog.list_worlds()
        self.world_list.blockSignals(True)
        self.world_list.clear()
        for summary in summaries:
            item = QListWidgetItem()
            item.setData(WORLD_ITEM_ROLE, summary)
            item.setSizeHint(QSize(400, LIST_ROW_HEIGHT))
            item.setToolTip(
                f"{summary.path}\n{summary.error}" if summary.error else str(summary.path)
            )
            self.world_list.addItem(item)
        selected_item = None
        for row in range(self.world_list.count()):
            item = self.world_list.item(row)
            summary = item.data(WORLD_ITEM_ROLE)
            if isinstance(summary, WorldSummary) and summary.id == select_id:
                selected_item = item
                break
        if selected_item is None and self.world_list.count() > 0:
            selected_item = self.world_list.item(0)
        self.world_list.setCurrentItem(selected_item)
        self.world_list.blockSignals(False)

        count = len(summaries)
        invalid = sum(1 for summary in summaries if not summary.valid)
        count_text = f"{count} 个世界"
        if invalid:
            count_text += f" · {invalid} 个无法读取"
        self.count_label.setText(count_text)
        self.world_list.setVisible(count > 0)
        self.empty_label.setVisible(count == 0)
        self._update_detail()

    def _on_selection_changed(self, *_args) -> None:
        self._update_detail()

    def _set_status(self, text: str, color: str) -> None:
        self.status_label.setText(text)
        self.status_label.setStyleSheet(f"color: {color};")

    def _update_detail(self) -> None:
        running = self._session is not None
        summary = self.selected_summary()
        if summary is None:
            self.detail_title.setText("选择一个世界")
            self.detail_seed.setText("")
            self.detail_body.setText(
                "世界列表是空的。创建世界后，这里会显示种子、角色数量、区块数量和上次游玩时间。"
            )
            self.detail_path.setText("")
            self.delete_button.setEnabled(False)
        elif not summary.valid:
            self.detail_title.setText(summary.name)
            self.detail_seed.setText("存档无法读取")
            self.detail_body.setText(summary.error or "未知错误")
            self.detail_path.setText(_display_path(summary.path))
            self.detail_path.setToolTip(str(summary.path))
            self.delete_button.setEnabled(not running)
        else:
            self.detail_title.setText(summary.name)
            self.detail_seed.setText(f"种子  {summary.seed}")
            self.detail_body.setText(
                f"角色  {summary.actor_count}   ·   人类 {summary.human_count}   ·   AI {summary.ai_count}\n"
                f"区块  {summary.chunks}\n"
                f"最后游玩  {_format_moment(summary.updated_at, summary.modified_at)}\n"
                f"存档大小  {_format_size(summary.size_bytes)}"
            )
            self.detail_path.setText(_display_path(summary.path))
            self.detail_path.setToolTip(str(summary.path))
            self.delete_button.setEnabled(not running)

        if running:
            state = self._session.poll() if self._session is not None else None
            running_clients = state.running_clients if state is not None else 0
            client_count = state.client_count if state is not None else 0
            self.detail_title.setText(self._active_summary.name if self._active_summary else "")
            self.detail_seed.setText("正在运行")
            if self._active_summary is not None:
                self.detail_body.setText(
                    f"种子  {self._active_summary.seed}\n"
                    f"客户端  {running_clients} / {client_count} 个运行中\n"
                    "服务端与所有客户端由本管理界面统一管理。\n"
                    "关闭所有客户端后，本地服务端会自动停止。"
                )
                self.detail_path.setText(_display_path(self._active_summary.path))
                self.detail_path.setToolTip(str(self._active_summary.path))
            self.start_button.setEnabled(False)
            self.stop_button.setEnabled(True)
            self.add_player_button.setEnabled(True)
            self.delete_button.setEnabled(False)
        else:
            self.start_button.setEnabled(summary is not None and summary.valid)
            self.stop_button.setEnabled(False)
            self.add_player_button.setEnabled(False)
            self.start_button.show()
            self.stop_button.hide()
            self._set_status("未启动", "#7a9081")

        can_manage = not running
        self.new_button.setEnabled(can_manage)
        self.refresh_button.setEnabled(can_manage)
        if self._new_action is not None:
            self._new_action.setEnabled(can_manage)
        if self._refresh_action is not None:
            self._refresh_action.setEnabled(can_manage)
        self.world_list.setEnabled(can_manage)
        self.start_button.setVisible(not running)
        self.stop_button.setVisible(running)
        self.add_player_button.setVisible(running)
        if running:
            self._set_status("正在启动世界…", "#8fd5ac")
        self.empty_label.setVisible(self.world_list.count() == 0)
        self.footer_label.setText(
            f"存档目录  {_display_path(self.catalog.saves_dir)}   ·   "
            f"服务端会话文件  {_display_path(self.session_file)}"
        )

    # -------------------------------------------------------------- actions

    def _new_world(self) -> None:
        if self._session is not None:
            return
        dialog = NewWorldDialog(self)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        try:
            summary = self.catalog.create_world(dialog.name_value, dialog.seed_value)
        except (WorldError, ValueError, OSError) as error:
            QMessageBox.warning(self, "无法创建世界", str(error))
            return
        self.refresh_worlds(select_id=summary.id)
        self.world_list.setFocus()

    def _delete_selected(self) -> None:
        if self._session is not None:
            return
        summary = self.selected_summary()
        if summary is None:
            return
        answer = QMessageBox.question(
            self,
            "删除世界",
            f"确定删除“{summary.name}”吗？\n\n{summary.path}\n\n"
            "这个世界的存档文件会被移除，无法恢复。",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if answer != QMessageBox.StandardButton.Yes:
            return
        try:
            self.catalog.delete_world(summary)
        except (OSError, ValueError) as error:
            QMessageBox.warning(self, "无法删除世界", str(error))
            return
        self.refresh_worlds()
        self.world_list.setFocus()

    def _start_selected(self) -> None:
        if self._session is not None:
            return
        summary = self.selected_summary()
        if summary is None or not summary.valid:
            return
        session = LocalGameSession(
            summary.path,
            session_file=self.session_file,
            root=self.root,
            log_dir=self.log_dir,
        )
        error_message: str | None = None
        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        try:
            session.start()
        except (GameSessionError, OSError) as error:
            error_message = str(error)
        finally:
            QApplication.restoreOverrideCursor()
        if error_message is not None:
            QMessageBox.warning(self, "无法启动世界", error_message)
            return

        self._session = session
        self._active_summary = summary
        self._client_exit_seen_at = None
        self._tick_timer.start()
        self.refresh_worlds(select_id=summary.id)
        self._update_detail()
        self._set_status("● 服务端运行中   ● 客户端启动中…", "#8fd5ac")
        if self.isVisible():
            self.raise_()

    def _add_player(self) -> None:
        if self._session is None or self._stopping:
            return
        state = self._session.poll()
        if not state.server_running:
            return
        name, accepted = QInputDialog.getText(
            self,
            "添加本机玩家",
            "新角色名称（留空使用默认名称）：",
            text=f"玩家 {state.client_count + 1}",
        )
        if not accepted:
            return
        clean = name.strip() or None
        if clean is not None:
            try:
                clean = normalize_actor_name(clean, "human")
            except ValueError as error:
                QMessageBox.warning(self, "无法添加玩家", str(error))
                return
        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        try:
            self._session.start_client(clean)
        except (GameSessionError, OSError) as error:
            QApplication.restoreOverrideCursor()
            QMessageBox.warning(self, "无法添加玩家", str(error))
            return
        QApplication.restoreOverrideCursor()
        self._update_detail()
        self._set_status("已打开新的客户端窗口。", "#8fd5ac")

    def _stop_session(self) -> None:
        if self._session is None or self._stopping:
            return
        self._stopping = True
        self.stop_button.setEnabled(False)
        self._set_status("正在停止服务端和客户端…", "#e6c17a")
        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        try:
            session = self._session
            session.stop()
        finally:
            QApplication.restoreOverrideCursor()
            self._stopping = False
        self._session = None
        self._active_summary = None
        self._tick_timer.stop()
        self.refresh_worlds()
        self._set_status("未启动", "#7a9081")

    def _tick(self) -> None:
        if self._session is None or self._stopping:
            return
        state = self._session.poll()
        if state.server_running and state.client_running:
            self._client_exit_seen_at = None
            self._set_status(
                f"● 服务端运行中   ● 客户端 {state.running_clients}/{state.client_count} 个运行中",
                "#8fd5ac",
            )
            return
        if not state.client_running and state.server_running:
            if self._client_exit_seen_at is None:
                self._client_exit_seen_at = time.monotonic()
                self._set_status("客户端已退出，等待服务端保存并关闭…", "#e6c17a")
                return
            if time.monotonic() - self._client_exit_seen_at < 1.5:
                return
            # Closing the last client stops the server. If it is still alive
            # after the grace period, stop the session ourselves.
            self._finish_session(show_error=state.client_exit_code not in (0, None))
            return
        if not state.server_running and state.client_running:
            self._finish_session(show_error=True)
            return
        self._finish_session(
            show_error=(
                state.client_exit_code not in (0, None)
                or state.server_exit_code not in (0, None)
            )
        )

    def _finish_session(self, *, show_error: bool) -> None:
        if self._session is None:
            return
        session = self._session
        summary = self._active_summary
        state = session.poll()
        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        try:
            session.stop()
        finally:
            QApplication.restoreOverrideCursor()
        server_log = session.read_log("server")
        client_log = session.read_log("client")
        self._session = None
        self._active_summary = None
        self._client_exit_seen_at = None
        self._tick_timer.stop()
        self.refresh_worlds(select_id=summary.id if summary is not None else None)
        self._set_status("未启动", "#7a9081")
        if show_error:
            lines = [
                f"客户端退出码：{state.client_exit_code if state.client_exit_code is not None else '运行中'}，"
                f"服务端退出码：{state.server_exit_code if state.server_exit_code is not None else '运行中'}。"
            ]
            if client_log:
                lines.extend(["", "客户端日志：", client_log[-2000:]])
            if server_log:
                lines.extend(["", "服务端日志：", server_log[-2500:]])
            if len(lines) == 1:
                lines.append("没有可读取的日志。")
            QMessageBox.warning(self, "世界已停止", "\n".join(lines))

    # -------------------------------------------------------------- lifecycle

    def closeEvent(self, event) -> None:  # noqa: N802 - Qt API name
        if self._session is not None:
            answer = QMessageBox.question(
                self,
                "退出管理界面",
                "世界正在运行。退出会停止客户端和服务端，确定继续吗？",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No,
            )
            if answer != QMessageBox.StandardButton.Yes:
                event.ignore()
                return
            self._stop_session()
        self._tick_timer.stop()
        super().closeEvent(event)


def run_manager(
    *,
    saves_dir: str | Path | None = None,
    session_file: str | Path = DEFAULT_SESSION_FILE,
) -> int:
    app = QApplication.instance() or QApplication([])
    app.setApplicationName("Adventure World Manager")
    apply_dark_theme(app)
    catalog = WorldCatalog(saves_dir) if saves_dir is not None else WorldCatalog()
    window = WorldListWindow(catalog, session_file=session_file)
    window.show()
    window.raise_()
    window.activateWindow()
    window.world_list.setFocus()
    return app.exec()
