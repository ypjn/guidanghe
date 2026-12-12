"""整理结果定位：从「已移动 12 个」这类结果直接打开，按真实去向查看这批文件。

数据只来自 {root}/.organizer/history.db 的持久化批次记录（批次 ID + 逐项
动作），所以关闭程序、重新打开窗口后仍能核对同一批文件到底在哪里。

界面约束：
- 按真实去向分组（移动成功的批次按目标文件夹分组），每组都能
  「在文件夹中显示」；
- 顶部按实际动作统计 已移动 / 留在原处 / 失败 / 未执行 / 已撤销，
  不按计划数量推算；
- 组内文件名用实际目标名；同时保留原位置说明，便于核对。
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from datetime import datetime
from typing import Callable, Dict, List, Optional, Sequence

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from storage import (
    ActionRecord,
    BatchRecord,
    STATUS_CANCELLED,
    STATUS_CONFLICT,
    STATUS_FAILED,
    STATUS_MOVED,
    STATUS_PAUSED,
    STATUS_PLANNED,
    STATUS_SKIPPED,
    STATUS_UNDONE,
    Storage,
)
from ui_theme import (
    AMBER,
    INK,
    MUTE,
    PREVIEW_ACCENT,
    PREVIEW_INK,
    PREVIEW_LINE,
    PREVIEW_MUTED,
    PREVIEW_PAPER,
    PREVIEW_TINT,
    RIBBON,
    WHITE,
)

CATEGORY_MOVED = "moved"
CATEGORY_STAYED = "stayed"
CATEGORY_FAILED = "failed"
CATEGORY_PENDING = "pending"
CATEGORY_UNDONE = "undone"

CATEGORY_LABELS = {
    CATEGORY_MOVED: "已移动",
    CATEGORY_STAYED: "留在原处",
    CATEGORY_FAILED: "失败",
    CATEGORY_PENDING: "未执行",
    CATEGORY_UNDONE: "已撤销",
}
CATEGORY_ORDER = [
    CATEGORY_MOVED,
    CATEGORY_STAYED,
    CATEGORY_FAILED,
    CATEGORY_PENDING,
    CATEGORY_UNDONE,
]

_STATUS_CATEGORY = {
    STATUS_MOVED: CATEGORY_MOVED,
    STATUS_FAILED: CATEGORY_FAILED,
    STATUS_SKIPPED: CATEGORY_STAYED,
    STATUS_UNDONE: CATEGORY_UNDONE,
    STATUS_PLANNED: CATEGORY_PENDING,
    STATUS_CANCELLED: CATEGORY_PENDING,
    STATUS_PAUSED: CATEGORY_PENDING,
    STATUS_CONFLICT: CATEGORY_FAILED,
}


def format_batch_time(value: str) -> str:
    """把持久化的时间写成人能读的样子：今天 19:47 / 12月06日 09:12。"""
    text = (value or "").strip()
    if not text:
        return "时间未知"
    parsed = None
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M"):
        try:
            parsed = datetime.strptime(text, fmt)
            break
        except ValueError:
            continue
    if parsed is None:
        try:
            parsed = datetime.fromisoformat(text)
        except ValueError:
            return text
    now = datetime.now()
    if parsed.date() == now.date():
        return f"今天 {parsed:%H:%M}"
    if parsed.year == now.year:
        return f"{parsed:%m月%d日 %H:%M}"
    return f"{parsed:%Y年%m月%d日 %H:%M}"


def action_category(action: ActionRecord) -> str:
    """把一条持久化动作归入用户能理解的四类结果（外加已撤销）。"""
    return _STATUS_CATEGORY.get(action.status, CATEGORY_PENDING)


def batch_counts(actions: Sequence[ActionRecord]) -> Dict[str, int]:
    counts = {key: 0 for key in CATEGORY_ORDER}
    for action in actions:
        counts[action_category(action)] += 1
    return counts


def resolve_inside(root: str, rel: str) -> str:
    """把相对路径解析到整理根目录内；越界、绝对路径、空路径返回空串。"""
    if not rel or os.path.isabs(rel):
        return ""
    try:
        root_real = os.path.realpath(os.path.abspath(root))
        candidate = os.path.realpath(os.path.join(root_real, rel))
        if os.path.commonpath([candidate, root_real]) != root_real:
            return ""
        return candidate
    except (OSError, ValueError):
        return ""


@dataclass
class BatchRow:
    name: str
    status_label: str
    detail: str
    full_path: str
    source_rel: str
    target_rel: str


@dataclass
class BatchGroup:
    key: str
    category: str
    category_label: str
    folder_rel: str
    folder_abs: str
    rows: List[BatchRow] = field(default_factory=list)

    @property
    def title(self) -> str:
        path = self.folder_rel or "根目录"
        return f"{self.category_label} · {len(self.rows)} 个 · {path}"

    @property
    def folder_exists(self) -> bool:
        return bool(self.folder_abs) and os.path.isdir(self.folder_abs)


def _display_name(action: ActionRecord, category: str) -> str:
    if category == CATEGORY_MOVED:
        rel = action.target_rel or action.source_rel
    else:
        rel = action.source_rel or action.target_rel
    return os.path.basename(rel) or rel


def _full_path(root: str, action: ActionRecord, category: str,
               target_root: str = "") -> str:
    if category == CATEGORY_MOVED:
        return resolve_inside(target_root or root, action.target_rel) or ""
    return resolve_inside(root, action.source_rel) or ""


def _folder_rel(action: ActionRecord, category: str) -> str:
    rel = action.target_rel if category == CATEGORY_MOVED else action.source_rel
    return os.path.dirname(rel or "")


def build_batch_groups(root: str,
                       actions: Sequence[ActionRecord],
                       target_root: str = "") -> List[BatchGroup]:
    """按「真实去向 / 现在的所在地」分组；同一类里再按所在文件夹分组。

    第二批双根批次：已移动的文件在 target_root 下，其余状态仍在来源 root 下。
    """
    target_base = target_root or root
    groups: Dict[str, BatchGroup] = {}
    for action in actions:
        category = action_category(action)
        folder_rel = _folder_rel(action, category)
        key = f"{category}|{os.path.normcase(folder_rel)}"
        group = groups.get(key)
        if group is None:
            group = BatchGroup(
                key=key,
                category=category,
                category_label=CATEGORY_LABELS[category],
                folder_rel=folder_rel,
                # 根目录下的文件 folder_rel 为空；这时「在文件夹中显示」应该
                # 打开整理根目录本身，而不是整组都没有按钮。
                folder_abs=resolve_inside(
                    target_base if category == CATEGORY_MOVED else root,
                    folder_rel or ".") or "",
            )
            groups[key] = group
        detail_parts = []
        if category == CATEGORY_MOVED:
            detail_parts.append(f"原位置：{action.source_rel}")
        elif category in (CATEGORY_STAYED, CATEGORY_PENDING):
            detail_parts.append("没有移动，仍在原位置")
        elif category == CATEGORY_UNDONE:
            detail_parts.append("已撤销，已回到原位置")
        elif category == CATEGORY_FAILED:
            detail_parts.append(action.error or "没能移动")
        if action.override_note:
            detail_parts.append(action.override_note)
        group.rows.append(BatchRow(
            name=_display_name(action, category),
            status_label=CATEGORY_LABELS[category],
            detail="；".join(detail_parts),
            full_path=_full_path(root, action, category, target_base),
            source_rel=action.source_rel,
            target_rel=action.target_rel,
        ))
    ordered: List[BatchGroup] = []
    for category in CATEGORY_ORDER:
        member = [g for g in groups.values() if g.category == category]
        member.sort(key=lambda g: (g.folder_rel or "", g.title))
        for group in member:
            group.rows.sort(key=lambda row: row.name)
            ordered.append(group)
    return ordered


def summary_text(counts: Dict[str, int]) -> str:
    parts = []
    for key in CATEGORY_ORDER:
        count = counts.get(key, 0)
        if count:
            parts.append(f"{CATEGORY_LABELS[key]} {count} 个")
    return " · ".join(parts) if parts else "这批记录里还没有文件动作"


class BatchLocateDialog(QDialog):
    """按真实去向查看某一批文件；数据来自 history.db，可反复重开核对。"""

    def __init__(self, root: str, batch_id: Optional[int], *,
                 storage: Optional[Storage] = None,
                 reveal: Optional[Callable[[str], str]] = None,
                 parent=None):
        super().__init__(parent)
        self.root = os.path.abspath(root)
        # 双根批次的目标文件夹；旧批次为来源 root（读取批次记录后确定）。
        self.target_base = self.root
        self.batch_id = int(batch_id) if batch_id is not None else None
        self._own_storage = storage is None
        self._storage = storage
        self._reveal = reveal
        self._groups: List[BatchGroup] = []
        self.batch: Optional[BatchRecord] = None
        self.counts: Dict[str, int] = {}
        self._group_buttons: List[QPushButton] = []
        self._row_labels: List[QLabel] = []
        self._cards = []
        self._load_error = ""

        self.setWindowTitle("这批文件在哪里")
        self.setModal(False)
        self.resize(760, 620)
        self.setMinimumSize(620, 460)
        self.setStyleSheet(
            f"QDialog{{background:{WHITE};}}"
            f"QLabel{{color:{PREVIEW_INK};}}"
        )

        self._build_ui()
        self.refresh_batch()

    def refresh_batch(self) -> None:
        self._load_error = ""
        self._groups = []
        self.batch = None
        self.feedback_label.clear()
        self._load_batch()
        self._render()

    # ---------------- 数据 ----------------

    def _storage_or_none(self) -> Optional[Storage]:
        if self._storage is None:
            try:
                self._storage = Storage(self.root, read_only=True)
            except Exception as exc:  # sqlite3 错误等不能让结果框崩掉
                self._load_error = f"无法读取「{self.root}」的整理记录。请确认来源和 .organizer 文件夹仍在。"
                return None
        return self._storage

    def _load_batch(self) -> None:
        storage = self._storage_or_none()
        if storage is None:
            return
        try:
            if self.batch_id is None:
                self.batch_id = storage.latest_locatable_id()
                if self.batch_id is None:
                    self._load_error = f"「{self.root}」还没有移动过文件。请核对上次整理时选择的来源。"
                    return
            self.batch = storage.get_batch(self.batch_id)
        except Exception as exc:  # sqlite3 错误统一留在对话框里说明
            self._load_error = f"读取批次记录失败：{exc}"
            self.batch = None
        if self.batch is None and not self._load_error:
            self._load_error = (
                f"没有找到批次 #{self.batch_id} 的记录。"
                "可能记录已被清理，或这个文件夹不是当时的整理位置。")
        if self.batch is not None:
            try:
                self.target_base = storage.batch_target_base(self.batch)
            except Exception:
                self.target_base = self.root
            self._groups = build_batch_groups(
                self.root, self.batch.actions, self.target_base)
            self.counts = batch_counts(self.batch.actions)

    # ---------------- 界面 ----------------

    def _build_ui(self) -> None:
        lay = QVBoxLayout(self)
        lay.setContentsMargins(18, 16, 18, 14)
        lay.setSpacing(10)

        self.title_label = QLabel("这批文件在哪里")
        self.title_label.setStyleSheet(
            f"font-size:20px;font-weight:700;color:{PREVIEW_INK};")
        lay.addWidget(self.title_label)

        self.headline_label = QLabel("")
        self.headline_label.setTextFormat(Qt.TextFormat.PlainText)
        self.headline_label.setWordWrap(True)
        self.headline_label.setStyleSheet(f"color:{PREVIEW_MUTED};font-size:12.5px;")
        lay.addWidget(self.headline_label)

        self.summary_label = QLabel("")
        self.summary_label.setObjectName("batchLocateSummary")
        self.summary_label.setWordWrap(True)
        self.summary_label.setStyleSheet(
            f"color:{INK};background:{PREVIEW_PAPER};"
            f"border:1px solid {PREVIEW_LINE};border-radius:6px;"
            "padding:6px 10px;font-size:13px;")
        lay.addWidget(self.summary_label)

        search_row = QHBoxLayout()
        self.name_filter = QLineEdit()
        self.name_filter.setPlaceholderText("输入原文件名或整理后的文件名，支持部分名称")
        self.name_filter.setAccessibleName("在这批文件中按名称查找")
        self.name_filter.setClearButtonEnabled(True)
        self.name_filter.textChanged.connect(self._filter_rows)
        search_row.addWidget(self.name_filter, 1)
        self.match_label = QLabel()
        search_row.addWidget(self.match_label)
        lay.addLayout(search_row)

        self.error_label = QLabel("")
        self.error_label.setTextFormat(Qt.TextFormat.PlainText)
        self.error_label.setWordWrap(True)
        self.error_label.setStyleSheet(
            f"color:{RIBBON};background:#FFF7F4;"
            f"border:1px solid {PREVIEW_LINE};border-radius:6px;padding:6px 10px;")
        self.error_label.hide()
        lay.addWidget(self.error_label)

        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.scroll_body = QWidget()
        self.scroll_body.setStyleSheet(f"background:{WHITE};")
        self.scroll_layout = QVBoxLayout(self.scroll_body)
        self.scroll_layout.setContentsMargins(0, 0, 0, 0)
        self.scroll_layout.setSpacing(8)
        self.scroll_layout.addStretch(1)
        self.scroll.setWidget(self.scroll_body)
        lay.addWidget(self.scroll, 1)

        self.feedback_label = QLabel("")
        self.feedback_label.setTextFormat(Qt.TextFormat.PlainText)
        self.feedback_label.setWordWrap(True)
        self.feedback_label.setStyleSheet(f"color:{PREVIEW_MUTED};font-size:12px;")
        lay.addWidget(self.feedback_label)

        row = QHBoxLayout()
        row.addStretch(1)
        self.btn_close = QPushButton("关闭")
        self.btn_close.setAutoDefault(False)
        self.btn_close.clicked.connect(self.close)
        row.addWidget(self.btn_close)
        lay.addLayout(row)

    def _clear_groups(self) -> None:
        while self.scroll_layout.count() > 1:
            item = self.scroll_layout.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.hide()
                widget.deleteLater()
        self._cards = []
        self._group_buttons = []
        self._row_labels = []

    def _render(self) -> None:
        self._clear_groups()
        self.name_filter.setEnabled(bool(self._groups))
        self.match_label.clear()
        if self._load_error:
            self.error_label.setText(self._load_error)
            self.error_label.show()
            self.headline_label.setText("")
            self.summary_label.setText("")
            return
        self.error_label.hide()
        batch = self.batch
        assert batch is not None
        created = format_batch_time(batch.created_at)
        where = f"批次 #{batch.batch_id} · {created} · 来源：{self.root}"
        if os.path.normcase(self.target_base) != os.path.normcase(self.root):
            where += f" · 整理到：{self.target_base}"
        self.headline_label.setText(where)
        self.summary_label.setText(summary_text(self.counts))
        first_row = 0
        for group in self._groups:
            card = self._build_group_card(group)
            self.scroll_layout.insertWidget(first_row, card)
            first_row += 1
        if not self._groups:
            empty = QLabel("这批记录里还没有文件动作。")
            empty.setStyleSheet(f"color:{MUTE};padding:12px;")
            self.scroll_layout.insertWidget(0, empty)
        self._filter_rows(self.name_filter.text())

    def _filter_rows(self, query: str) -> None:
        """只筛选已载入的批次，输入时无需重扫磁盘或重建所有控件。"""
        word = query.strip().casefold()
        total = 0
        for card, title, group, entries in self._cards:
            count = 0
            for widget, names in entries:
                matched = any(word in name for name in names)
                widget.setVisible(matched)
                count += int(matched)
            card.setVisible(count > 0)
            title.setText(group.title if not word else
                          f"{group.category_label} · 匹配 {count} 个 · {group.folder_rel or '根目录'}")
            total += count
        self.match_label.setText((f"找到 {total} 个" if total else "这批里没有匹配的文件") if word else "")
        self.feedback_label.clear()
        self.scroll.verticalScrollBar().setValue(0)

    def _build_group_card(self, group: BatchGroup) -> QWidget:
        card = QFrame()
        card.setObjectName("batchLocateGroup")
        card.setStyleSheet(
            f"QFrame#batchLocateGroup{{background:#FFFFFF;"
            f"border:1px solid {PREVIEW_LINE};border-radius:7px;}}")
        lay = QVBoxLayout(card)
        lay.setContentsMargins(12, 8, 12, 8)
        lay.setSpacing(4)

        head = QHBoxLayout()
        title = QLabel(group.title)
        title.setTextFormat(Qt.TextFormat.PlainText)
        title.setStyleSheet(
            f"color:{PREVIEW_ACCENT};font-size:13px;font-weight:650;")
        title.setWordWrap(True)
        title.setToolTip(group.folder_abs or group.folder_rel)
        head.addWidget(title, 1)
        btn = QPushButton("在文件夹中显示")
        btn.setAutoDefault(False)
        btn.setEnabled(group.folder_exists and self._reveal is not None)
        btn.setToolTip(
            group.folder_abs or "这个文件夹现在不存在（可能已被移动或删除）")
        btn.setStyleSheet(
            f"QPushButton{{color:{PREVIEW_ACCENT};background:#FFFFFF;"
            f"border:1px solid {PREVIEW_LINE};border-radius:5px;"
            "padding:2px 8px;font-size:11.5px;}"
            f"QPushButton:hover{{background:{PREVIEW_TINT};}}")
        btn.clicked.connect(lambda _=False, g=group: self._on_reveal(g))
        self._group_buttons.append(btn)
        head.addWidget(btn)
        lay.addLayout(head)

        entries = []
        self._cards.append((card, title, group, entries))
        for row in group.rows:
            item = QWidget()
            row_lay = QHBoxLayout(item)
            row_lay.setContentsMargins(0, 0, 0, 0)
            line = QLabel()
            line.setTextFormat(Qt.TextFormat.PlainText)
            text = f"{row.name}　—　{row.detail}"
            exists = bool(row.full_path and os.path.exists(row.full_path))
            if not exists:
                text += "（记录的位置已找不到文件）"
            line.setText(text)
            line.setWordWrap(True)
            line.setStyleSheet(f"color:{INK};font-size:12.5px;")
            if row.full_path:
                line.setToolTip(row.full_path)
                line.setTextInteractionFlags(
                    Qt.TextInteractionFlag.TextSelectableByMouse)
            row_lay.addWidget(line, 1)
            locate = QPushButton("定位文件")
            locate.setAccessibleName(f"定位文件 {row.name}")
            locate.setAutoDefault(False)
            locate.setEnabled(exists and self._reveal is not None)
            locate.clicked.connect(lambda _=False, r=row, c=group.category: self._reveal_file(r, c))
            row_lay.addWidget(locate)
            lay.addWidget(item)
            names = tuple(os.path.basename(p).casefold() for p in (row.source_rel, row.target_rel))
            entries.append((item, names))
            self._row_labels.append(line)
        return card

    # ---------------- 动作 ----------------

    def _reveal_file(self, row: BatchRow, category: str) -> None:
        moved = category == CATEGORY_MOVED
        path = resolve_inside(self.target_base if moved else self.root,
                              row.target_rel if moved else row.source_rel)
        if not path or path != row.full_path or not os.path.exists(path):
            self.feedback_label.setText("记录的位置已找不到文件，可能已被移动、改名或撤销。")
            return
        if self._reveal is not None:
            self.feedback_label.setText(self._reveal(path) or f"已在文件管理器中定位：{path}")

    def _on_reveal(self, group: BatchGroup) -> None:
        if self._reveal is None:
            return
        message = self._reveal(group.folder_abs)
        if message:
            self.feedback_label.setText(message)
        else:
            self.feedback_label.setText(
                f"已在文件管理器中打开：{group.folder_abs}")

    def closeEvent(self, event):  # noqa: N802 - Qt 接口
        if self._own_storage and self._storage is not None:
            try:
                self._storage.close()
            except Exception:
                pass
            self._storage = None
        super().closeEvent(event)
