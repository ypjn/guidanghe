"""
归档盒 — 首次打开引导。

第一次整理先出现联网 AI，可以配置，也可以先去整理。
其后逐步高亮：选择文件夹 → 扫描 → 核对预览 → 开始整理。
每一步旁边是一张说明卡片，可以「跳过」或「下一步」。
卡片里的「不再提示」只在点击「跳过」或「完成」时生效：勾选后写入
product_prefs（guide_dont_show=True），以后启动不再自动弹出。
没勾选则每次启动都会再显示。帮助菜单里的「重新查看引导」不受该设置影响。
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Callable, Optional

from PySide6.QtCore import QEvent, QObject, QPoint, QPointF, QRect, QTimer, Qt
from PySide6.QtGui import QColor, QKeyEvent, QMouseEvent, QPainter
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

import product_prefs

log = logging.getLogger(__name__)

_HOLE_PAD = 6
_CARD_WIDTH = 380
_GAP = 14
_DIM = QColor(15, 23, 42, 150)


@dataclass(frozen=True)
class GuideStep:
    title: str
    body: str
    target: Callable[[], Optional[QWidget]]
    next_label: str = ""
    extra_label: str = ""


def _first_visible(host: QWidget, names: tuple[str, ...]) -> Callable[[], Optional[QWidget]]:
    """目标按顺序取第一个当前可见的控件。主界面里很多控件只在有数据后才显示，
    所以每一步都给出可见的备选，避免高亮落空。"""

    def pick() -> Optional[QWidget]:
        for name in names:
            widget = getattr(host, name, None)
            if widget is not None and widget.isVisible():
                return widget
        return None

    return pick


def default_steps(host: QWidget) -> list[GuideStep]:
    """引导步骤，目标控件取自主窗口的已有属性。缺失的控件会退化为居中提示。"""
    return [
        GuideStep(
            "联网 AI",
            "拿不准的文件可以问联网 AI。现在也可以先整理。",
            lambda: None,
            next_label="先去整理",
            extra_label="配置联网 AI",
        ),
        GuideStep(
            "选择文件夹",
            "在这里粘贴要整理的文件夹路径，或点「选择文件夹」选中它。"
            "磁盘、主目录和系统目录不能选。",
            _first_visible(host, ("command_strip", "path_edit")),
        ),
        GuideStep(
            "扫描",
            "选好文件夹后会出现「扫描」按钮，点它开始扫描。"
            "扫描只读取文件名和位置，不会移动任何文件。",
            _first_visible(host, ("btn_scan", "path_edit")),
        ),
        GuideStep(
            "核对预览",
            "扫描后，每一行是一个文件的去向。勾选的文件会被移动；"
            "「待定」的文件默认不勾选，需要的话自己勾上。",
            _first_visible(host, ("table", "home_empty")),
        ),
        GuideStep(
            "开始整理",
            "确认无误后点「开始整理」。弹出确认框后，还要再点一次"
            "「确认开始整理」才会真正移动文件。",
            _first_visible(host, ("btn_execute", "step_execute")),
        ),
    ]


class FirstRunGuide(QWidget):
    """覆盖在主窗口上的引导层。只负责展示和导航，不修改任何业务状态。"""

    def __init__(self, host: QWidget, steps: list[GuideStep]) -> None:
        super().__init__(host)
        if not steps:
            raise ValueError("引导至少需要一步")
        self._host = host
        self._steps = list(steps)
        self._index = 0
        self._finished = False
        self._pressed: Optional[QWidget] = None

        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)

        self._card = QFrame(self)
        self._card.setObjectName("guideCard")
        self._card.setFixedWidth(_CARD_WIDTH)
        self._card.setStyleSheet(
            "QFrame#guideCard { background: #FFFFFF; border: 1px solid #CBD5E1;"
            " border-radius: 10px; }"
            "QLabel#guideTitle { color: #0F172A; font-size: 15px; font-weight: 600; }"
            "QLabel#guideBody { color: #334155; font-size: 13px; }"
            "QLabel#guideCounter { color: #64748B; font-size: 12px; }"
            "QCheckBox { color: #475569; font-size: 12px; }"
        )

        layout = QVBoxLayout(self._card)
        layout.setContentsMargins(18, 16, 18, 14)
        layout.setSpacing(8)

        self._counter = QLabel(self._card)
        self._counter.setObjectName("guideCounter")
        layout.addWidget(self._counter)

        self._title = QLabel(self._card)
        self._title.setObjectName("guideTitle")
        self._title.setWordWrap(True)
        layout.addWidget(self._title)

        self._body = QLabel(self._card)
        self._body.setObjectName("guideBody")
        self._body.setWordWrap(True)
        layout.addWidget(self._body)

        layout.addSpacing(6)
        self._dont_show = QCheckBox("不再提示", self._card)
        self._dont_show.setToolTip(
            "勾选后点「跳过」或「完成」，以后打开归档盒不再自动显示引导。"
            "可在「帮助」菜单里重新查看。"
        )
        layout.addWidget(self._dont_show)

        buttons = QHBoxLayout()
        buttons.setSpacing(8)
        self._btn_skip = QPushButton("跳过", self._card)
        self._btn_prev = QPushButton("上一步", self._card)
        self._btn_extra = QPushButton("配置联网 AI", self._card)
        self._btn_extra.setObjectName("guideConfigureAi")
        self._btn_extra.hide()
        self._btn_next = QPushButton("下一步", self._card)
        self._btn_next.setDefault(True)
        for btn in (self._btn_skip, self._btn_prev, self._btn_extra, self._btn_next):
            btn.setMinimumHeight(30)
            btn.setMinimumWidth(80)
        buttons.addWidget(self._btn_skip)
        buttons.addStretch(1)
        buttons.addWidget(self._btn_prev)
        buttons.addWidget(self._btn_extra)
        buttons.addWidget(self._btn_next)
        layout.addLayout(buttons)

        self._btn_skip.clicked.connect(self._skip)
        self._btn_prev.clicked.connect(self._go_prev)
        self._btn_extra.clicked.connect(self._configure_ai)
        self._btn_next.clicked.connect(self._go_next)

        host.installEventFilter(self)
        self.setGeometry(host.rect())
        self._refresh()
        self.show()
        self.raise_()
        self.setFocus()

        # 目标控件可能在布局稳定后移动、或因数据出现而显示/隐藏，定时同步高亮位置
        self._last_key: object = None
        self._timer = QTimer(self)
        self._timer.setInterval(150)
        self._timer.timeout.connect(self._sync)
        self._timer.start()

    # ----- 状态 -----

    @property
    def index(self) -> int:
        return self._index

    @property
    def finished(self) -> bool:
        return self._finished

    def set_dont_show_checked(self, checked: bool) -> None:
        self._dont_show.setChecked(bool(checked))

    def _current_target(self) -> Optional[QWidget]:
        target = self._steps[self._index].target()
        if target is None or not target.isVisible():
            return None
        return target

    # ----- 导航 -----

    def _configure_ai(self) -> None:
        opener = getattr(self._host, "on_ai_settings", None)
        if callable(opener):
            opener()

    def _go_prev(self) -> None:
        if self._index > 0:
            self._index -= 1
            self._refresh()

    def _go_next(self) -> None:
        if self._index < len(self._steps) - 1:
            self._index += 1
            self._refresh()
        else:
            self._finish()

    def _skip(self) -> None:
        self._finish()

    def _finish(self) -> None:
        if self._finished:
            return
        self._finished = True
        self._timer.stop()
        if self._dont_show.isChecked():
            try:
                product_prefs.set_guide_dont_show(True)
            except OSError:
                log.exception("保存「不再提示」失败")
        self._host.removeEventFilter(self)
        self.hide()
        self.deleteLater()

    def keyPressEvent(self, event: QKeyEvent) -> None:
        if event.key() == Qt.Key.Key_Escape:
            self._skip()
            return
        if event.key() in (Qt.Key.Key_Right, Qt.Key.Key_Return, Qt.Key.Key_Enter):
            self._go_next()
            return
        if event.key() == Qt.Key.Key_Left:
            self._go_prev()
            return
        super().keyPressEvent(event)

    # ----- 绘制与布局 -----

    def _refresh(self) -> None:
        step = self._steps[self._index]
        self._counter.setText(f"{self._index + 1} / {len(self._steps)}")
        self._title.setText(step.title)
        self._body.setText(step.body)
        self._btn_prev.setEnabled(self._index > 0)
        last = self._index == len(self._steps) - 1
        self._btn_next.setText(step.next_label or ("完成" if last else "下一步"))
        if step.extra_label:
            self._btn_extra.setText(step.extra_label)
            self._btn_extra.show()
            self._card.setFixedWidth(520)
        else:
            self._btn_extra.hide()
            self._card.setFixedWidth(_CARD_WIDTH)
        self._layout_card()
        self.update()
        self._last_key = self._geometry_key()

    def _geometry_key(self) -> tuple:
        target = self._current_target()
        hole = None
        if target is not None:
            r = self._hole_rect(target)
            hole = (r.x(), r.y(), r.width(), r.height())
        return (self._index, self.width(), self.height(), hole)

    def _sync(self) -> None:
        if self._finished:
            return
        key = self._geometry_key()
        if key != self._last_key:
            self._last_key = key
            self._layout_card()
            self.update()

    def _layout_card(self) -> None:
        self._card.adjustSize()
        size = self._card.sizeHint()
        width = self._card.width()
        height = size.height()
        bounds = self.rect()
        target = self._current_target()
        if target is None:
            x = bounds.center().x() - width // 2
            y = bounds.center().y() - height // 2
        else:
            hole = self._hole_rect(target)
            x = hole.center().x() - width // 2
            below = hole.bottom() + _GAP
            if below + height <= bounds.bottom():
                y = below
            else:
                y = hole.top() - _GAP - height
            # 放不下时（例如目标在窗口底部）退回到窗口中央，避免遮挡目标
            if y < bounds.top():
                y = bounds.center().y() - height // 2
        x = max(bounds.left() + 8, min(x, bounds.right() - width - 8))
        y = max(bounds.top() + 8, min(y, bounds.bottom() - height - 8))
        self._card.setGeometry(x, y, width, height)

    def _to_overlay(self, target: QWidget, local: QPoint) -> QPoint:
        """把目标控件内的坐标换算到遮罩坐标。

        注意：QWidget.mapTo(parent) 要求 parent 是目标的祖先，遮罩不是，
        所以必须经过全局坐标中转。
        """
        return self.mapFromGlobal(target.mapToGlobal(local))

    def _hole_rect(self, target: QWidget) -> QRect:
        top_left = self._to_overlay(target, QPoint(0, 0))
        return QRect(top_left, target.size()).adjusted(
            -_HOLE_PAD, -_HOLE_PAD, _HOLE_PAD, _HOLE_PAD)

    def paintEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        painter = QPainter(self)
        try:
            painter.setRenderHint(QPainter.RenderHint.Antialiasing, False)
            full = self.rect()
            target = self._current_target()
            if target is None:
                painter.fillRect(full, _DIM)
                return
            hole = self._hole_rect(target).intersected(full)
            # 用四块矩形围出挖空区域，不依赖合成模式，行为在不同显卡上一致
            painter.fillRect(QRect(full.left(), full.top(), full.width(),
                                   hole.top() - full.top()), _DIM)
            painter.fillRect(QRect(full.left(), hole.bottom() + 1, full.width(),
                                   full.bottom() - hole.bottom()), _DIM)
            painter.fillRect(QRect(full.left(), hole.top(), hole.left() - full.left(),
                                   hole.height()), _DIM)
            painter.fillRect(QRect(hole.right() + 1, hole.top(),
                                   full.right() - hole.right(), hole.height()), _DIM)
            painter.setPen(QColor("#1E88E5"))
            painter.drawRect(hole.adjusted(0, 0, -1, -1))
        finally:
            painter.end()

    def _click_receiver(self, event) -> Optional[QWidget]:
        """挖空区域内的点击转发给高亮控件；遮罩其余部分的点击被吞掉。"""
        target = self._current_target()
        if target is None:
            return None
        pos = event.position().toPoint()
        if not self._hole_rect(target).contains(pos):
            return None
        local = target.mapFromGlobal(self.mapToGlobal(pos))
        return target.childAt(local) or target

    def _forward_mouse(self, receiver: QWidget, event, kind: QEvent.Type) -> None:
        local = receiver.mapFromGlobal(self.mapToGlobal(event.position().toPoint()))
        forwarded = QMouseEvent(
            kind,
            QPointF(local),
            QPointF(local),
            QPointF(event.globalPosition()),
            event.button(),
            event.buttons(),
            event.modifiers(),
        )
        QApplication.sendEvent(receiver, forwarded)

    def mousePressEvent(self, event) -> None:  # noqa: N802
        self._pressed = self._click_receiver(event)
        if self._pressed is not None:
            self._forward_mouse(self._pressed, event, QEvent.Type.MouseButtonPress)
        event.accept()

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802
        receiver = self._pressed
        self._pressed = None
        if receiver is not None:
            self._forward_mouse(receiver, event, QEvent.Type.MouseButtonRelease)
        event.accept()

    def eventFilter(self, obj: QObject, event: QEvent) -> bool:
        if obj is self._host and event.type() in (QEvent.Type.Resize, QEvent.Type.Move):
            if not self._finished:
                self.setGeometry(self._host.rect())
                self._layout_card()
        return False


def show_first_run_guide(host: QWidget) -> FirstRunGuide:
    """立即显示引导（帮助菜单用），不读取「不再提示」设置。"""
    guide = FirstRunGuide(host, default_steps(host))
    guide.raise_()
    return guide


def should_auto_show() -> bool:
    """启动时是否自动显示引导：只有用户勾选过「不再提示」才不显示。读取失败时按显示处理。"""
    try:
        return not product_prefs.load_prefs().guide_dont_show
    except Exception:
        log.exception("读取引导设置失败，按显示处理")
        return True


def schedule_first_run_guide(host: QWidget, delay_ms: int = 400,
                             on_created: Optional[Callable[[FirstRunGuide], None]] = None) -> None:
    """启动时调用：若用户未勾选「不再提示」，等窗口布局稳定后显示引导。"""

    def _run() -> None:
        if not should_auto_show():
            return
        try:
            guide = show_first_run_guide(host)
        except Exception:  # 引导失败不应阻止主程序使用
            log.exception("首次引导显示失败")
            return
        if on_created is not None:
            on_created(guide)

    QTimer.singleShot(delay_ms, _run)
