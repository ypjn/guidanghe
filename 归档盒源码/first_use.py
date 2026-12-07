"""新手主线：首页主操作与整页「整理后的文件放在哪里？」。

这一页只做一件事：让第一次用归档盒的人先把「文件会放到哪里」选清楚，
再看预览、再确认移动。整页铺满主窗口客户区，系统标题栏保持不动。

- 来源名称写在标题下面；
- 两张等权重的卡片：整理到当前文件夹 / 整理到其他文件夹；
  第二条路要等第二批双根验收后才开放，这里只留入口与说明；
- 扫描时说明正在做什么、已经找到多少；停止申请与已停止分开；
- 扫描失败时可以重试。

页面只负责显示与发信号，不改任何文件，也不直接调用扫描逻辑。
"""
from __future__ import annotations

import os
import time

from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from ui_theme import (
    AMBER,
    AMBER_BG,
    AMBER_LINE,
    INK,
    LINE,
    MUTE,
    PREVIEW_ACCENT,
    PREVIEW_INK,
    PREVIEW_LINE,
    PREVIEW_MUTED,
    PREVIEW_PAPER,
    PREVIEW_TINT,
    WHITE,
)

#: 首页和整页共用的一句话：先看预览，确认后才移动文件。
PROMISE_SENTENCE = "先看预览，确认后才移动文件。"

#: 进度多久没刷新才显示「最后更新」。
LAST_UPDATE_QUIET_SECONDS = 4


def format_last_update(age_seconds: float, clock_text: str) -> str:
    """把「距离上次进度多久」写成一句给人看的话。

    age_seconds < 4 时返回空字符串（正常刷新，不必打扰）；
    更久没刷新时返回「最后更新 10:00:01（9 秒前）」。
    """
    try:
        age = max(0, int(age_seconds))
    except (TypeError, ValueError):
        return ""
    if age < LAST_UPDATE_QUIET_SECONDS:
        return ""
    clock_text = (clock_text or "").strip()
    if clock_text:
        return f"最后更新 {clock_text}（{age} 秒前）"
    return f"最后更新（{age} 秒前）"


def _repolish(widget: QWidget) -> None:
    style = widget.style()
    style.unpolish(widget)
    style.polish(widget)
    widget.update()


class _ChoiceCard(QFrame):
    """可点选的大卡片：左对齐标题 + 一行说明 + 可选徽标。

    用 QFrame 而不是 QPushButton，是因为卡片里要放两段不同字号的文字。
    键盘（回车/空格）和鼠标都能选。
    """

    clicked = Signal()

    def __init__(self, title: str, detail: str, badge: str = "",
                 parent: QWidget | None = None):
        super().__init__(parent)
        self.setObjectName("firstUseCard")
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        # 只在「按下和松开都在卡片里」时算点击，扫过卡片不会误触。
        self._pressed_inside = False
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setSizePolicy(QSizePolicy.Policy.Expanding,
                           QSizePolicy.Policy.Expanding)
        # 两张卡片高度一致：等权重的第一眼观感。
        self.setMinimumHeight(104)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(18, 16, 18, 16)
        lay.setSpacing(6)
        self.title_label = QLabel(title)
        self.title_label.setWordWrap(True)
        self.title_label.setStyleSheet(
            f"color:{PREVIEW_INK};font-size:16px;font-weight:700;")
        lay.addWidget(self.title_label)
        self.detail_label = QLabel(detail)
        self.detail_label.setWordWrap(True)
        self.detail_label.setStyleSheet(
            f"color:{PREVIEW_MUTED};font-size:12.5px;")
        lay.addWidget(self.detail_label)
        lay.addStretch(1)
        self.badge_label = None
        if badge:
            self.badge_label = QLabel(badge)
            self.badge_label.setStyleSheet(
                f"color:{AMBER};background:{AMBER_BG};"
                f"border:1px solid {AMBER_LINE};border-radius:8px;"
                "padding:2px 8px;font-size:11px;")
            self.badge_label.setAlignment(Qt.AlignmentFlag.AlignLeft)
            badge_row = QHBoxLayout()
            badge_row.setContentsMargins(0, 0, 0, 0)
            badge_row.addWidget(self.badge_label)
            badge_row.addStretch(1)
            lay.addLayout(badge_row)
        self.setAccessibleName(title)

    def text(self) -> str:
        """卡片上所有文字（测试与无障碍用）。"""
        parts = [self.title_label.text(), self.detail_label.text()]
        if self.badge_label is not None:
            parts.append(self.badge_label.text())
        return "\n".join(parts)

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self._pressed_inside = self.rect().contains(
                event.position().toPoint())
        super().mousePressEvent(event)

    def mouseReleaseEvent(self, event):
        inside = (
            event.button() == Qt.MouseButton.LeftButton
            and self._pressed_inside
            and self.rect().contains(event.position().toPoint())
        )
        self._pressed_inside = False
        if inside:
            self.clicked.emit()
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def keyPressEvent(self, event):
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter,
                           Qt.Key.Key_Space):
            self.clicked.emit()
            event.accept()
            return
        super().keyPressEvent(event)

    def enterEvent(self, event):
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        super().enterEvent(event)

    def focusInEvent(self, event):
        _repolish(self)
        super().focusInEvent(event)

    def focusOutEvent(self, event):
        _repolish(self)
        super().focusOutEvent(event)


_CARD_AND_PANEL_STYLE = f"""
QWidget#firstUsePage {{ background: {PREVIEW_PAPER}; }}
QFrame#firstUseCard {{
    background: #FFFFFF;
    border: 1px solid {PREVIEW_LINE};
    border-radius: 10px;
}}
QFrame#firstUseCard:hover {{
    border-color: {PREVIEW_ACCENT};
    background: {PREVIEW_TINT};
}}
QFrame#firstUseCard:focus {{
    border-color: {PREVIEW_ACCENT};
    background: {PREVIEW_TINT};
}}
QFrame#firstUseScanPanel, QFrame#firstUseStoppedPanel {{
    background: #FFFFFF;
    border: 1px solid {PREVIEW_LINE};
    border-radius: 10px;
}}
"""


class DestinationPage(QWidget):
    """整页：选「整理后的文件放在哪里」，并显示这一批的扫描进度。"""

    backRequested = Signal()
    destinationChosen = Signal(str)   # "same" / "other"
    stopRequested = Signal()
    retryRequested = Signal()

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self.setObjectName("firstUsePage")
        self.setStyleSheet(_CARD_AND_PANEL_STYLE)
        self.setAutoFillBackground(True)
        # QWidget 子类要显式开启 styled background，否则 QSS 的 background 不绘制，
        # 整页会「透」出下面的首页内容。
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self._source_root = ""
        self._state = "choice"
        self._last_seen_at = 0.0
        self._last_clock = ""
        self._elapsed_timer = QTimer(self)
        self._elapsed_timer.setInterval(1000)
        self._elapsed_timer.timeout.connect(self.refresh_wait_text)
        self._build_ui()
        self.show_choice()

    # ---------------------------------------------------------------- 构建
    def _build_ui(self) -> None:
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)

        self._inner = inner = QWidget()
        inner.setMaximumWidth(1000)
        inner.setSizePolicy(QSizePolicy.Policy.Expanding,
                            QSizePolicy.Policy.Preferred)
        inner_lay = QVBoxLayout(inner)
        inner_lay.setContentsMargins(0, 24, 0, 24)
        inner_lay.setSpacing(12)

        top_row = QHBoxLayout()
        top_row.setContentsMargins(0, 0, 0, 0)
        top_row.setSpacing(10)
        self.btn_back = QPushButton("← 返回")
        self.btn_back.setProperty("role", "nav")
        self.btn_back.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_back.setToolTip("回到首页，可以重新选文件夹")
        self.btn_back.setAccessibleName("返回首页")
        self.btn_back.clicked.connect(self.backRequested.emit)
        top_row.addWidget(self.btn_back)
        top_row.addStretch(1)
        self.step_label = QLabel("第 1 步 / 共 3 步")
        self.step_label.setStyleSheet(f"color:{MUTE};font-size:12px;")
        top_row.addWidget(self.step_label)
        inner_lay.addLayout(top_row)

        self.title_label = QLabel("整理后的文件放在哪里？")
        self.title_label.setWordWrap(True)
        self.title_label.setStyleSheet(
            f"color:{INK};font-size:24px;font-weight:700;")
        inner_lay.addWidget(self.title_label)

        source_row = QHBoxLayout()
        source_row.setContentsMargins(0, 0, 0, 0)
        source_row.setSpacing(6)
        source_tag = QLabel("来源")
        source_tag.setStyleSheet(
            f"color:{PREVIEW_ACCENT};font-size:12px;font-weight:700;")
        source_row.addWidget(source_tag)
        self.source_label = QLabel("（还没有选择）")
        self.source_label.setWordWrap(True)
        self.source_label.setTextFormat(Qt.TextFormat.PlainText)
        self.source_label.setStyleSheet(
            f"color:{PREVIEW_INK};font-size:14px;font-weight:600;")
        source_row.addWidget(self.source_label, 1)
        inner_lay.addLayout(source_row)
        # 来源名称先用 basename 写清楚；完整路径单独一行小字，方便核对但不抢视线。
        self.source_path_label = QLabel("")
        self.source_path_label.setTextFormat(Qt.TextFormat.PlainText)
        self.source_path_label.setWordWrap(True)
        self.source_path_label.setStyleSheet(
            f"color:{PREVIEW_MUTED};font-size:11.5px;")
        self.source_path_label.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextSelectableByMouse)
        inner_lay.addWidget(self.source_path_label)

        self.lead_label = QLabel(
            f"{PROMISE_SENTENCE}选好之后，会先把要移动的文件完整列出来，"
            "你看过预览再决定。现在文件都还在原处。")
        self.lead_label.setWordWrap(True)
        self.lead_label.setStyleSheet(f"color:{MUTE};font-size:13px;")
        inner_lay.addWidget(self.lead_label)

        cards_row = QHBoxLayout()
        cards_row.setContentsMargins(0, 8, 0, 0)
        cards_row.setSpacing(16)
        self.card_same = _ChoiceCard(
            "分类整理到当前文件夹",
            "整理到来源文件夹里的「_已整理」。\n"
            "先看完整预览，确认之后才会移动。")
        self.card_same.setAccessibleName("分类整理到当前文件夹")
        self.card_same.clicked.connect(
            lambda: self.destinationChosen.emit("same"))
        self.card_other = _ChoiceCard(
            "分类整理到其他文件夹",
            "选一个同一磁盘上的已有文件夹，把文件按分类整理过去。\n"
            "目标里原有的文件不会被覆盖，预览里能逐项核对。")
        self.card_other.setAccessibleName("分类整理到其他文件夹")
        self.card_other.clicked.connect(
            lambda: self.destinationChosen.emit("other"))
        cards_row.addWidget(self.card_same, 1)
        cards_row.addWidget(self.card_other, 1)
        self.cards_row_widget = QWidget()
        cards_lay = QVBoxLayout(self.cards_row_widget)
        cards_lay.setContentsMargins(0, 0, 0, 0)
        cards_lay.setSpacing(10)
        cards_holder = QWidget()
        cards_holder.setLayout(cards_row)
        cards_lay.addWidget(cards_holder)
        self.card_hint = QLabel(
            "选好之后先看预览；点「开始整理」时还会再确认一次。"
            "取消或返回都不会移动任何文件。")
        self.card_hint.setWordWrap(True)
        self.card_hint.setStyleSheet(f"color:{MUTE};font-size:12px;")
        cards_lay.addWidget(self.card_hint)
        inner_lay.addWidget(self.cards_row_widget)

        # 扫描进度面板 -------------------------------------------------
        self.scan_panel = QFrame()
        self.scan_panel.setObjectName("firstUseScanPanel")
        scan_lay = QVBoxLayout(self.scan_panel)
        scan_lay.setContentsMargins(18, 16, 18, 16)
        scan_lay.setSpacing(8)
        self.stage_label = QLabel("正在扫描…")
        self.stage_label.setWordWrap(True)
        self.stage_label.setStyleSheet(
            f"color:{PREVIEW_INK};font-size:16px;font-weight:700;")
        scan_lay.addWidget(self.stage_label)
        self.found_label = QLabel("正在数文件…")
        self.found_label.setStyleSheet(
            f"color:{PREVIEW_INK};font-size:14px;")
        scan_lay.addWidget(self.found_label)
        self.current_label = QLabel("")
        self.current_label.setWordWrap(False)
        self.current_label.setTextFormat(Qt.TextFormat.PlainText)
        self.current_label.setStyleSheet(f"color:{PREVIEW_MUTED};font-size:12px;")
        scan_lay.addWidget(self.current_label)
        bottom_row = QHBoxLayout()
        bottom_row.setContentsMargins(0, 0, 0, 0)
        bottom_row.setSpacing(10)
        self.updated_label = QLabel("")
        self.updated_label.setStyleSheet(f"color:{MUTE};font-size:12px;")
        bottom_row.addWidget(self.updated_label, 1)
        self.btn_stop = QPushButton("停止扫描")
        self.btn_stop.setProperty("role", "danger")
        self.btn_stop.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_stop.setToolTip("停止后会告诉你「已停止」，不会生成预览")
        self.btn_stop.clicked.connect(self._on_stop_clicked)
        bottom_row.addWidget(self.btn_stop)
        scan_lay.addLayout(bottom_row)
        inner_lay.addWidget(self.scan_panel)

        # 已停止 / 失败面板 -------------------------------------------
        self.stopped_panel = QFrame()
        self.stopped_panel.setObjectName("firstUseStoppedPanel")
        stopped_lay = QVBoxLayout(self.stopped_panel)
        stopped_lay.setContentsMargins(18, 16, 18, 16)
        stopped_lay.setSpacing(10)
        self.stopped_label = QLabel("")
        self.stopped_label.setWordWrap(True)
        self.stopped_label.setStyleSheet(
            f"color:{PREVIEW_INK};font-size:14px;")
        stopped_lay.addWidget(self.stopped_label)
        retry_row = QHBoxLayout()
        retry_row.setContentsMargins(0, 0, 0, 0)
        retry_row.setSpacing(10)
        self.btn_retry = QPushButton("重新扫描")
        self.btn_retry.setProperty("role", "primary")
        self.btn_retry.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_retry.setToolTip("再试一次；不会移动任何文件")
        self.btn_retry.clicked.connect(self.retryRequested.emit)
        retry_row.addWidget(self.btn_retry)
        retry_row.addStretch(1)
        stopped_lay.addLayout(retry_row)
        inner_lay.addWidget(self.stopped_panel)

        inner_lay.addStretch(1)
        outer.addWidget(inner, 0, Qt.AlignmentFlag.AlignHCenter)
        outer.addStretch(1)

    # ---------------------------------------------------------------- 状态
    def set_source(self, root: str) -> None:
        """写清这次要整理的来源文件夹。"""
        self._source_root = root or ""
        if self._source_root:
            name = os.path.basename(self._source_root.rstrip(os.sep)) \
                or self._source_root
            # 「来源」这个标签已经在行首，这里只写名称；完整路径放下一行小字。
            self.source_label.setText(name)
            self.source_label.setToolTip(
                f"这次要整理的来源文件夹：\n{self._source_root}")
            self.source_label.setAccessibleName(f"来源文件夹：{name}")
            self.source_path_label.setText(self._source_root)
            self.source_path_label.setToolTip(self._source_root)
        else:
            self.source_label.setText("（还没有选择）")
            self.source_label.setToolTip("")
            self.source_label.setAccessibleName("还没有选择来源文件夹")
            self.source_path_label.setText("")
            self.source_path_label.setToolTip("")

    def source_root(self) -> str:
        return self._source_root

    def state(self) -> str:
        return self._state

    def _set_state(self, state: str) -> None:
        self._state = state
        choice = state == "choice"
        scanning = state == "scanning"
        self.cards_row_widget.setVisible(choice)
        self.card_hint.setVisible(choice)
        self.scan_panel.setVisible(scanning)
        self.stopped_panel.setVisible(state in ("stopped", "failed"))
        if not scanning:
            self._elapsed_timer.stop()
        # 顶栏的步骤芯片已经用 1/2/3 表示进度；这一行只说明当前在做什么，
        # 不再重复写「第 1 步 / 共 3 步」，否则和顶栏高亮的第 2 步对不上。
        self.step_label.setText("选择去向" if choice else "整理预览")
        self.btn_back.setVisible(True)

    def show_choice(self) -> None:
        self._state = "choice"
        self._set_state("choice")
        self.title_label.setText("整理后的文件放在哪里？")
        self.lead_label.setText(
            f"{PROMISE_SENTENCE}选好之后，会先把要移动的文件完整列出来，"
            "你看过预览再决定。现在文件都还在原处。")
        self.scan_panel.hide()
        self.stopped_panel.hide()

    def show_scanning(self) -> None:
        self._state = "scanning"
        self._set_state("scanning")
        self.title_label.setText("正在扫描，先看预览再移动。")
        self.stage_label.setText("正在扫描…")
        self.found_label.setText("正在数文件…")
        self.current_label.setText("")
        self.updated_label.setText("")
        self._last_seen_at = time.monotonic()
        self._last_clock = time.strftime("%H:%M:%S")
        # 上一次「已申请停止」会把这个按钮改成「正在停止…」；
        # 重新扫描（比如重试）时要恢复成可再次点击的「停止扫描」。
        self.btn_stop.setText("停止扫描")
        self.btn_stop.setEnabled(True)
        self.btn_stop.setVisible(True)
        self._elapsed_timer.start()

    def update_scan(self, stage_text: str, seen: int | None,
                    current: str = "") -> None:
        """更新这一批扫描的进度。seen 为 None 表示还不知道总量。"""
        # 只在扫描态更新。停止/失败之后再迟到的一条进度不能把页面翻回
        # 「正在扫描…」，否则用户会以为任务还在跑。
        if self._state != "scanning":
            return
        if stage_text:
            self.stage_label.setText(stage_text)
        if seen is None:
            self.found_label.setText("正在扫描，还没数到文件…")
        else:
            self.found_label.setText(f"已找到 {int(seen)} 个文件")
        if current:
            self.current_label.setText(f"正在看：{current}")
            self.current_label.setToolTip(current)
        else:
            self.current_label.setText("")
            self.current_label.setToolTip("")
        self._last_seen_at = time.monotonic()
        self._last_clock = time.strftime("%H:%M:%S")
        self.updated_label.setText("")

    def refresh_wait_text(self) -> None:
        """每秒刷新一次「最后更新」：只有久没进度才出现。"""
        if self._state != "scanning":
            return
        age = time.monotonic() - self._last_seen_at
        self.updated_label.setText(format_last_update(age, self._last_clock))

    # ------------------------------------------------------- 扫描进度分项
    def set_stage(self, text: str) -> None:
        if self._state != "scanning":
            return
        if text:
            self.stage_label.setText(text)

    def set_progress(self, seen, current: str = "") -> None:
        """只更新「已找到多少 / 正在看哪个文件」，阶段文字由 set_stage 管。"""
        if self._state != "scanning":
            return
        if seen is None:
            self.found_label.setText("正在扫描，还没数到文件…")
        else:
            self.found_label.setText(f"已找到 {int(seen)} 个文件")
        self.set_current(current)

    def set_current(self, current: str) -> None:
        if self._state != "scanning":
            return
        if current:
            self.current_label.setText(f"正在看：{current}")
            self.current_label.setToolTip(current)
        else:
            self.current_label.setText("")
            self.current_label.setToolTip("")
        self._last_seen_at = time.monotonic()
        self._last_clock = time.strftime("%H:%M:%S")
        self.updated_label.setText("")

    def set_plan_progress(self, cur: int, total: int, filename: str = "") -> None:
        """扫描完成、在整理成预览时，报「已处理多少 / 共多少」。"""
        if self._state != "scanning":
            return
        if total:
            self.found_label.setText(f"已处理 {int(cur)} / {int(total)} 个文件")
        else:
            self.found_label.setText("正在整理成预览…")
        self.set_current(filename)

    def mark_idle_note(self, message: str) -> None:
        """扫描面板上的临时说明：不切换状态，只说明当前其实没有任务在跑。"""
        self.stage_label.setText(message)

    def mark_stop_requested(self) -> None:
        """已经收到停止申请，但文件操作还没收尾。"""
        self.stage_label.setText("已申请停止，正在结束当前文件…")
        self.btn_stop.setEnabled(False)
        self.btn_stop.setText("正在停止…")
        self.updated_label.setText("")

    def mark_stopped(self, message: str = "") -> None:
        """真的停了。和「已申请停止」分开说。"""
        self._state = "stopped"
        self._set_state("stopped")
        self._elapsed_timer.stop()
        self.title_label.setText("这次扫描已经停止")
        text = (message or "").strip()
        if text:
            self.stopped_label.setText(f"已停止：{text}")
        else:
            self.stopped_label.setText("已停止：文件没有移动，也没有生成预览。")
        self.btn_retry.setText("重新扫描")
        self.btn_retry.show()

    def mark_failed(self, message: str) -> None:
        """扫描没能开始或中途失败。"""
        self._state = "failed"
        self._set_state("failed")
        self._elapsed_timer.stop()
        self.title_label.setText("这次扫描没有完成")
        text = (message or "").strip() or "原因不明"
        self.stopped_label.setText(f"没能扫描：{text}")
        self.btn_retry.setText("重试")
        self.btn_retry.show()

    def _on_stop_clicked(self) -> None:
        self.mark_stop_requested()
        self.stopRequested.emit()

    # ---------------------------------------------------------------- 事件
    def keyPressEvent(self, event):
        if event.key() == Qt.Key.Key_Escape and self._state == "choice":
            self.backRequested.emit()
            event.accept()
            return
        super().keyPressEvent(event)

    def resizeEvent(self, event):
        # 内容区限宽 1000 并水平居中：窗口窄时按窗口留边，窗口宽时不至于把卡片拉得过宽。
        inner = getattr(self, "_inner", None)
        if inner is not None:
            width = max(240, min(1000, self.width() - 96))
            if inner.width() != width:
                inner.setFixedWidth(width)
        super().resizeEvent(event)
        # 卡片里的文字按宽度换行，不必手动处理。

    def hideEvent(self, event):
        # 页面收起后（预览生成完成、返回、切走）不能再每秒刷新「最后更新」：
        # 之前只在状态切换时停表，整页隐藏时状态仍是 scanning，会一直占着一个 1s 定时器。
        self._elapsed_timer.stop()
        super().hideEvent(event)
