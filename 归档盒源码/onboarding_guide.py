"""
归档盒 — 随当前状态出现的首次引导。

只讲用户眼前这一步：还没选目录时只讲怎么选，选好后才讲扫描，
有真实预览才讲核对，整理成功后才给出历史和撤销。
空面板不会被当成已经生成的预览。自动弹出和「帮助 → 重新查看引导」
共用同一个实例。点「知道了」记住这一步，点「跳过」或按 Esc 以后不再自动出现。
旧的 guide_dont_show 仍然有效。关闭后把焦点还给原来的控件。
有模态窗口或后台任务时先躲开，稍后再出现。
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Callable, Optional

from PySide6.QtCore import QEvent, QObject, QPoint, QPointF, QRect, QTimer, Qt
from PySide6.QtGui import QColor, QKeyEvent, QMouseEvent, QPainter
from PySide6.QtWidgets import (
    QApplication,
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

import product_prefs
from ui_theme import PREVIEW_ACCENT, PREVIEW_INK, PREVIEW_LINE, PREVIEW_MUTED

log = logging.getLogger(__name__)

_HOLE_PAD = 6
_CARD_WIDTH = 380
_GAP = 14
_DIM = QColor(23, 42, 37, 140)
_PHASES = ("choose", "scan", "review", "done")


@dataclass(frozen=True)
class GuideStep:
    phase: str
    title: str
    body: str
    target: Callable[[], Optional[QWidget]]
    actions: tuple[tuple[str, str], ...] = ()


def _widget(host: QWidget, name: str) -> Optional[QWidget]:
    widget = getattr(host, name, None)
    if widget is None or not widget.isVisible():
        return None
    return widget


def guide_blocked(host: QWidget) -> bool:
    """模态确认或后台任务进行时，引导不要盖住实际操作。"""
    if getattr(host, "_closing", False) or getattr(host, "_close_pending", False):
        return True
    if getattr(host, "_execute_confirming", False):
        return True
    task = getattr(host, "task", None)
    if task is not None and bool(getattr(task, "busy", False)):
        return True
    if getattr(host, "_working", False) or getattr(host, "_plan_working", False):
        return True
    card = getattr(host, "_network_ai_card", None)
    if card is not None and card.isVisible():
        return True
    # 整页「整理后的文件放在哪里？」盖住主界面时，旧的步骤引导会盖在新页面上，
    # 高亮的还是被遮住的控件；等整页收起后再按实际阶段恢复。
    page_visible = getattr(host, "_destination_visible", None)
    if callable(page_visible):
        try:
            if page_visible():
                return True
        except Exception:
            pass
    modal = QApplication.activeModalWidget()
    if modal is not None and modal is not host:
        return True
    return False


def _folder_ready(host: QWidget) -> bool:
    path = getattr(host, "path_edit", None)
    text = path.text().strip() if path is not None else ""
    if not text:
        return False
    scan = getattr(host, "btn_scan", None)
    return scan is not None and scan.isVisible() and scan.isEnabled()


def _real_preview(host: QWidget) -> bool:
    """有真实文件行才算预览。空状态面板不能当高亮目标。"""
    plan = getattr(host, "current_plan", None)
    valid = bool(getattr(host, "_plan_valid", False))
    total = int(getattr(plan, "total", 0) or 0) if plan is not None else 0
    if not valid or total <= 0:
        return False
    table = getattr(host, "table", None)
    if table is None or not table.isVisible():
        return False
    empty = getattr(host, "home_empty", None)
    if empty is not None and empty.isVisible():
        return False
    return True


def current_phase(host: QWidget) -> str:
    if _real_preview(host):
        return "review"
    if getattr(host, "_guide_organize_done", False) and _widget(host, "btn_history"):
        return "done"
    if getattr(host, "_guide_organize_done", False):
        return "done"
    if _folder_ready(host):
        return "scan"
    return "choose"


def _scan_body(host: QWidget) -> str:
    reader = getattr(host, "guide_scan_reads_body", None)
    if callable(reader):
        try:
            text = str(reader())
        except Exception:
            log.exception("读取扫描说明失败")
            text = ""
        if text.strip():
            return text.strip()
    return (
        "扫描会读取文件名、大小和修改时间。"
        "正文是否读取取决于当前设置。这一步不会移动文件。"
    )


def step_for(host: QWidget, phase: str | None = None) -> GuideStep:
    phase = phase or current_phase(host)
    if phase == "scan":
        return GuideStep(
            "scan",
            "扫描这个文件夹",
            _scan_body(host),
            lambda: _widget(host, "btn_scan") or _widget(host, "path_edit"),
        )
    if phase == "review":
        return GuideStep(
            "review",
            "核对去向和待定项",
            "每一行是一个文件的去向。请核对目标位置，待定项默认不会移动。"
            "只有你最后确认的项目才会进入执行。",
            lambda: _widget(host, "table"),
        )
    if phase == "done":
        return GuideStep(
            "done",
            "整理已完成",
            "可以查看这一次的历史，或撤销本次整理。撤销仍会先确认，并处理同名冲突。",
            lambda: _widget(host, "btn_history") or _widget(host, "btn_undo"),
            (("查看历史", "on_history"), ("撤销本次整理", "on_undo")),
        )
    return GuideStep(
        "choose",
        "先选一个文件夹",
        "选择一个低风险的样本目录。可以直接在路径框里输入，或点「选择文件夹」。"
        "先不要选磁盘、主目录或系统目录。",
        lambda: _widget(host, "path_edit") or _widget(host, "btn_browse"),
    )


def phase_seen(phase: str) -> bool:
    try:
        prefs = product_prefs.load_prefs()
    except Exception:
        log.exception("读取引导设置失败，按未看过处理")
        return False
    if prefs.guide_dont_show:
        return True
    return phase in _seen_set(prefs.guide_seen)


def _seen_set(raw: str) -> set[str]:
    return {part for part in str(raw or "").split(",") if part in _PHASES}


def should_auto_show(phase: str | None = None) -> bool:
    """旧的「不再提示」或这一步已经看过，就不再自动出现。"""
    if phase is None:
        try:
            return not product_prefs.load_prefs().guide_dont_show
        except Exception:
            return True
    return not phase_seen(phase)


class FirstRunGuide(QWidget):
    """盖在主窗口上的单张提示。只展示当前状态，不把用户点进还没发生的步骤。"""

    def __init__(self, host: QWidget, step: GuideStep | None = None) -> None:
        super().__init__(host)
        self._host = host
        self._step = step or step_for(host)
        self._finished = False
        self._pressed: Optional[QWidget] = None
        self._return_focus = QApplication.focusWidget()

        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)

        self._card = QFrame(self)
        self._card.setObjectName("guideCard")
        self._card.setFixedWidth(_CARD_WIDTH)
        self._card.setStyleSheet(
            "QFrame#guideCard { background: #FFFFFF; "
            f"border: 1px solid {PREVIEW_LINE}; border-radius: 8px; }}"
            f"QLabel#guideTitle {{ color: {PREVIEW_INK}; font-size: 15px; font-weight: 650; }}"
            f"QLabel#guideBody {{ color: {PREVIEW_MUTED}; font-size: 13px; }}"
            "QPushButton { min-height: 30px; padding: 0 12px; }"
        )

        layout = QVBoxLayout(self._card)
        layout.setContentsMargins(18, 16, 18, 14)
        layout.setSpacing(8)

        self._title = QLabel(self._card)
        self._title.setObjectName("guideTitle")
        self._title.setWordWrap(True)
        layout.addWidget(self._title)

        self._body = QLabel(self._card)
        self._body.setObjectName("guideBody")
        self._body.setWordWrap(True)
        layout.addWidget(self._body)

        self._actions = QHBoxLayout()
        self._actions.setSpacing(8)
        layout.addLayout(self._actions)

        buttons = QHBoxLayout()
        buttons.setSpacing(8)
        self._btn_skip = QPushButton("跳过", self._card)
        self._btn_ok = QPushButton("知道了", self._card)
        self._btn_ok.setDefault(True)
        self._btn_ok.setProperty("role", "primary")
        buttons.addWidget(self._btn_skip)
        buttons.addStretch(1)
        buttons.addWidget(self._btn_ok)
        layout.addLayout(buttons)

        self._btn_skip.clicked.connect(self._skip)
        self._btn_ok.clicked.connect(self._acknowledge)

        host.installEventFilter(self)
        self.setGeometry(host.rect())
        self._refresh()
        self.show()
        self.raise_()
        self.setFocus()

        self._last_key: object = None
        self._timer = QTimer(self)
        self._timer.setInterval(150)
        self._timer.timeout.connect(self.sync_from_host)
        self._timer.start()

    @property
    def phase(self) -> str:
        return self._step.phase

    @property
    def index(self) -> int:
        try:
            return _PHASES.index(self._step.phase)
        except ValueError:
            return 0

    @property
    def finished(self) -> bool:
        return self._finished

    def sync_from_host(self) -> None:
        if self._finished:
            return
        if guide_blocked(self._host):
            self.hide()
            return
        if not self.isVisible():
            self.show()
            self.raise_()
        step = step_for(self._host)
        changed = step.phase != self._step.phase or step.body != self._step.body
        self._step = step
        key = self._geometry_key()
        if changed or key != self._last_key:
            self._refresh()

    def _acknowledge(self) -> None:
        phase = self._step.phase
        try:
            product_prefs.mark_guide_seen(phase)
        except OSError:
            log.exception("保存引导进度失败")
        nxt = current_phase(self._host)
        if nxt != phase and not phase_seen(nxt):
            self._step = step_for(self._host, nxt)
            self._refresh()
            return
        self._close_overlay()

    def _skip(self) -> None:
        try:
            product_prefs.set_guide_dont_show(True)
        except OSError:
            log.exception("保存「不再提示」失败")
        self._close_overlay()

    def _close_overlay(self) -> None:
        if self._finished:
            return
        self._finished = True
        self._timer.stop()
        self._host.removeEventFilter(self)
        self.hide()
        target = self._return_focus
        self.deleteLater()
        if target is not None:
            try:
                target.setFocus()
            except RuntimeError:
                pass

    def _go_next(self) -> None:
        """测试和键盘仍能往下走，但只切到已经真实出现的下一步。"""
        order = list(_PHASES)
        start = self.index
        for phase in order[start + 1:]:
            if phase == "scan" and not _folder_ready(self._host):
                continue
            if phase == "review" and not _real_preview(self._host):
                continue
            if phase == "done" and not getattr(self._host, "_guide_organize_done", False):
                continue
            self._step = step_for(self._host, phase)
            self._refresh()
            return
        self._acknowledge()

    def _go_prev(self) -> None:
        order = list(_PHASES)
        for phase in reversed(order[:self.index]):
            self._step = step_for(self._host, phase)
            self._refresh()
            return

    def keyPressEvent(self, event: QKeyEvent) -> None:
        if event.key() == Qt.Key.Key_Escape:
            self._skip()
            return
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            self._acknowledge()
            return
        super().keyPressEvent(event)

    def _refresh(self) -> None:
        self._title.setText(self._step.title)
        self._body.setText(self._step.body)
        while self._actions.count():
            item = self._actions.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.deleteLater()
        for label, method_name in self._step.actions:
            button = QPushButton(label, self._card)
            button.clicked.connect(
                lambda _checked=False, name=method_name: self._call_host(name))
            self._actions.addWidget(button)
        if self._step.actions:
            self._actions.addStretch(1)
        self._layout_card()
        self.update()
        self._last_key = self._geometry_key()

    def _call_host(self, method_name: str) -> None:
        method = getattr(self._host, method_name, None)
        if not callable(method):
            return
        self._close_overlay()
        method()

    def _current_target(self) -> Optional[QWidget]:
        target = self._step.target()
        if target is None or not target.isVisible():
            return None
        if target is getattr(self._host, "home_empty", None):
            return None
        return target

    def _geometry_key(self) -> tuple:
        target = self._current_target()
        hole = None
        if target is not None:
            rect = self._hole_rect(target)
            hole = (rect.x(), rect.y(), rect.width(), rect.height())
        return (self._step.phase, self._step.body, self.width(), self.height(), hole)

    def _layout_card(self) -> None:
        self._card.adjustSize()
        size = self._card.sizeHint()
        width = _CARD_WIDTH
        height = max(size.height(), self._card.sizeHint().height())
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
            if y < bounds.top():
                y = bounds.center().y() - height // 2
        x = max(bounds.left() + 8, min(x, bounds.right() - width - 8))
        y = max(bounds.top() + 8, min(y, bounds.bottom() - height - 8))
        self._card.setGeometry(x, y, width, height)

    def _to_overlay(self, target: QWidget, local: QPoint) -> QPoint:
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
            painter.fillRect(QRect(full.left(), full.top(), full.width(),
                                   hole.top() - full.top()), _DIM)
            painter.fillRect(QRect(full.left(), hole.bottom() + 1, full.width(),
                                   full.bottom() - hole.bottom()), _DIM)
            painter.fillRect(QRect(full.left(), hole.top(), hole.left() - full.left(),
                                   hole.height()), _DIM)
            painter.fillRect(QRect(hole.right() + 1, hole.top(),
                                   full.right() - hole.right(), hole.height()), _DIM)
            painter.setPen(QColor(PREVIEW_ACCENT))
            painter.drawRect(hole.adjusted(0, 0, -1, -1))
        finally:
            painter.end()

    def _click_receiver(self, event) -> Optional[QWidget]:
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


def show_first_run_guide(host: QWidget, *, force: bool = True) -> Optional[FirstRunGuide]:
    """帮助菜单和自动引导都从这里进来，已经打开时只抬到最前。"""
    current = getattr(host, "_first_run_guide", None)
    if current is not None and not current.finished:
        current.sync_from_host()
        if not current.finished:
            current.raise_()
            return current
    if not force and (guide_blocked(host) or phase_seen(current_phase(host))):
        return None
    if guide_blocked(host):
        return None
    guide = FirstRunGuide(host)
    host._first_run_guide = guide
    return guide


def sync_contextual_guide(host: QWidget) -> Optional[FirstRunGuide]:
    """主窗口状态变化时调用。没打开自动引导时什么也不做。"""
    if not getattr(host, "_guide_auto", False):
        return None
    current = getattr(host, "_first_run_guide", None)
    if current is not None and not current.finished:
        current.sync_from_host()
        return None if current.finished else current
    if guide_blocked(host):
        return None
    phase = current_phase(host)
    if phase_seen(phase):
        return None
    return show_first_run_guide(host, force=False)


class NetworkAiCard(QWidget):
    """第一次整理前的联网 AI 卡。只有两个按钮，和整理引导的进度分开记。"""

    def __init__(self, host: QWidget) -> None:
        super().__init__(host)
        self._host = host
        self._finished = False
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self._card = QFrame(self)
        self._card.setObjectName("networkAiCard")
        self._card.setFixedWidth(460)
        self._card.setStyleSheet(
            "QFrame#networkAiCard { background: #FFFFFF; "
            f"border: 1px solid {PREVIEW_LINE}; border-radius: 8px; }}"
            f"QLabel#guideTitle {{ color: {PREVIEW_INK}; font-size: 15px; font-weight: 650; }}"
            f"QLabel#guideBody {{ color: {PREVIEW_MUTED}; font-size: 13px; }}"
            "QPushButton { min-height: 30px; padding: 0 12px; }"
        )
        layout = QVBoxLayout(self._card)
        layout.setContentsMargins(18, 16, 18, 14)
        layout.setSpacing(8)
        self._title = QLabel("联网 AI", self._card)
        self._title.setObjectName("guideTitle")
        layout.addWidget(self._title)
        self._body = QLabel(
            "拿不准的文件可以问联网 AI。现在也可以先整理。",
            self._card,
        )
        self._body.setObjectName("guideBody")
        self._body.setWordWrap(True)
        layout.addWidget(self._body)
        buttons = QHBoxLayout()
        self._btn_configure = QPushButton("配置联网 AI", self._card)
        self._btn_configure.setObjectName("guideConfigureAi")
        self._btn_organize = QPushButton("先去整理", self._card)
        self._btn_organize.setObjectName("guideOrganizeNow")
        self._btn_organize.setDefault(True)
        buttons.addWidget(self._btn_configure)
        buttons.addStretch(1)
        buttons.addWidget(self._btn_organize)
        layout.addLayout(buttons)
        self._btn_configure.clicked.connect(self._configure)
        self._btn_organize.clicked.connect(self._organize)
        self._fit()
        self.show()
        self.raise_()
        self.setFocus()
        host.installEventFilter(self)

    @property
    def finished(self) -> bool:
        return self._finished

    def _fit(self) -> None:
        top = 0
        menu_bar = getattr(self._host, "menuBar", None)
        if callable(menu_bar):
            menu = menu_bar()
            if menu is not None and menu.isVisible():
                top = menu.height()
        self.setGeometry(0, top, self._host.width(), max(1, self._host.height() - top))
        self._place()

    def _place(self) -> None:
        self._card.adjustSize()
        size = self._card.sizeHint()
        self._card.setGeometry(
            max(12, (self.width() - self._card.width()) // 2),
            max(12, (self.height() - size.height()) // 2),
            self._card.width(),
            size.height(),
        )

    def eventFilter(self, obj: QObject, event: QEvent) -> bool:
        if obj is self._host and event.type() in (QEvent.Type.Resize, QEvent.Type.Move):
            if not self._finished:
                self._fit()
        return False

    def paintEvent(self, event) -> None:  # noqa: N802
        painter = QPainter(self)
        painter.fillRect(self.rect(), _DIM)
        painter.end()

    def _configure(self) -> None:
        opener = getattr(self._host, "on_ai_settings", None)
        accepted = False
        if callable(opener):
            accepted = bool(opener())
        if not accepted:
            self.raise_()
            self.setFocus()
            return
        from ai_fallback import load_settings
        settings = load_settings()
        product_prefs.set_network_ai_card_dismissed(True)
        label = settings.provider_label() if settings.ready() else "联网 AI"
        self._body.setText(
            f"已配置 {label}。下次打开不再自动出现这张卡片。"
            "点「先去整理」就去选文件夹。"
        )
        self._place()
        self.raise_()
        self.setFocus()

    def _organize(self) -> None:
        if self._finished:
            return
        self._finished = True
        product_prefs.set_network_ai_card_dismissed(True)
        self.hide()
        self._host._guide_auto = True
        sync_contextual_guide(self._host)

    def keyPressEvent(self, event: QKeyEvent) -> None:  # noqa: N802
        event.accept()


def schedule_first_run_guide(host: QWidget, delay_ms: int = 400,
                             on_created: Optional[Callable[[FirstRunGuide], None]] = None) -> None:
    """启动后等布局稳定。若当时有对话框或后台任务，过一会儿再试。"""
    host._guide_auto = True

    def _run() -> None:
        if not getattr(host, "_guide_auto", False):
            return
        try:
            if not product_prefs.load_prefs().network_ai_card_dismissed:
                current = getattr(host, "_network_ai_card", None)
                if current is None or current.finished:
                    host._network_ai_card = NetworkAiCard(host)
                else:
                    current.raise_()
                return
            guide = sync_contextual_guide(host)
        except Exception:
            log.exception("首次引导显示失败")
            return
        if guide is not None and on_created is not None:
            on_created(guide)
            return
        phase = current_phase(host)
        if guide_blocked(host) and not phase_seen(phase):
            QTimer.singleShot(delay_ms, _run)

    QTimer.singleShot(delay_ms, _run)
