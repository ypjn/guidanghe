"""设置和显示菜单共用的外观选择器。"""

from __future__ import annotations

from PySide6.QtCore import QRect, QRectF, QSize, Qt
from PySide6.QtGui import QColor, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import (
    QButtonGroup, QHBoxLayout, QLabel, QRadioButton, QSizePolicy, QStyle,
    QStyleOptionButton, QVBoxLayout, QWidget,
)

from ui_theme import DARK, LIGHT, theme_controller


_MODES = {"system": "跟随系统", "light": "浅色 · 雾蓝", "dark": "深色 · 极夜"}


def _window(painter: QPainter, colors: dict[str, str]) -> None:
    """在 120 × 66 的逻辑坐标中画出窗口、文件列表和主操作。"""
    def block(x, y, w, h, key, radius=1.5):
        painter.setBrush(QColor(colors[key]))
        painter.drawRoundedRect(QRectF(x, y, w, h), radius, radius)

    painter.setPen(Qt.PenStyle.NoPen)
    block(0, 0, 120, 66, "zone", 0)
    block(0, 0, 120, 13, "menu", 0)
    for x in (7, 13, 19):
        block(x, 5, 3, 3, "subtle")
    block(8, 19, 34, 4, "ink")
    block(88, 17, 24, 8, "accent", 3)
    block(7, 29, 106, 31, "paper", 4)
    for y, width in ((34, 28), (43, 36), (52, 24)):
        block(13, y, 4, 4, "accent", 1)
        block(21, y, width, 3, "subtle")
        block(73, y, 30, 3, "edge")


class _ModeButton(QRadioButton):
    """整块缩略图可点，保留原生单选按钮的文字、焦点和键盘行为。"""

    def __init__(self, mode: str, parent: QWidget):
        super().__init__(_MODES[mode], parent)
        self.mode = mode
        self.setObjectName("appearance_" + mode)
        self.setAccessibleName(self.text())
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)

    def sizeHint(self):
        return super().sizeHint() + QSize(0, 78)

    def hitButton(self, pos):
        return self.rect().contains(pos)

    def paintEvent(self, event):
        opt = QStyleOptionButton()
        self.initStyleOption(opt)
        label = super().sizeHint()
        opt.rect = QRect((self.width() - label.width()) // 2, 78,
                         label.width(), label.height())
        p = QPainter(self)
        self.style().drawControl(QStyle.ControlElement.CE_RadioButton, opt, p, self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        width = min(130, self.width() - 8)
        frame = QRectF((self.width() - width) / 2, 4, width, 66)
        path = QPainterPath()
        path.addRoundedRect(frame, 7, 7)
        # 跟随系统的明暗两半共用一套几何，切换父窗口外观不改变示意图。
        p.save()
        p.setClipPath(path)
        p.translate(frame.topLeft())
        p.scale(width / 120, 1)
        if self.mode != "dark":
            _window(p, LIGHT)
        if self.mode == "system":
            p.setClipRect(QRectF(60, 0, 60, 66), Qt.ClipOperation.IntersectClip)
        if self.mode != "light":
            _window(p, DARK)
        p.restore()
        colors = DARK if theme_controller().dark else LIGHT
        edge = "accent" if self.isChecked() or self.hasFocus() else "border"
        p.setPen(QPen(QColor(colors[edge]), 2 if self.isChecked() else 1))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawPath(path)
        p.end()


class AppearancePicker(QWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setAccessibleName("外观")
        self._controller = theme_controller()
        self.group = QButtonGroup(self)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(10)
        row = QHBoxLayout()
        row.setSpacing(8)
        layout.addLayout(row)
        self.buttons = {}
        for mode in _MODES:
            button = _ModeButton(mode, self)
            self.buttons[mode] = button
            self.group.addButton(button)
            row.addWidget(button, 1)
        self.status = QLabel(self)
        self.status.setWordWrap(True)
        self.status.setTextFormat(Qt.TextFormat.PlainText)
        layout.addWidget(self.status)
        # 只处理用户点击或键盘操作。同步其他窗口的 setChecked 不会触发保存。
        self.group.buttonClicked.connect(self._choose)
        self._controller.changed.connect(self._sync)
        self._sync()

    def _sync(self):
        self.buttons[self._controller.mode].setChecked(True)
        for button in self.buttons.values():
            button.update()
        current = _MODES["dark" if self._controller.dark else "light"]
        self.status.setText(f"当前使用{current}")

    def _choose(self, button):
        if button.mode == self._controller.mode:
            self._sync()
            return
        try:
            self._controller.set_mode(button.mode)
        except OSError as exc:
            self._sync()
            self.status.setText(f"外观设置未保存，请重试。{exc}")
