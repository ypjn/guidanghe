"""预览里「目标文件夹已有同名文件」这一行的处理对话框。

只负责对照和填选择，不移动任何文件：
- 对照现在的位置与目标文件夹里已有的同名文件（位置 / 大小 / 修改时间）；
- 可以留在原处、改个文件名，或换一个整理目录；
- 真正的移动仍要回到预览，确认之后才发生。
"""

from __future__ import annotations

import os
from datetime import datetime

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QComboBox, QDialog, QGridLayout, QHBoxLayout, QLabel, QLineEdit,
    QPushButton, QVBoxLayout, QWidget,
)

from ui_theme import (
    AMBER, AMBER_BG, AMBER_LINE, INK, LINE, MUTE, PREVIEW_ACCENT,
    PREVIEW_INK, PREVIEW_LINE, PREVIEW_MUTED, RIBBON, WHITE,
)

ACTION_KEEP = "keep"
ACTION_APPLY = "apply"
ACTION_CANCEL = "cancel"

SAME_FILE_TOLERANCE_SECONDS = 2

# Windows 上不能出现在文件名里的字符；预览里的改名最终要落到磁盘，
# 在 Mac 上能存下的名字换到 Windows 可能直接失败，所以提前挡住。
_WINDOWS_BAD_CHARS = set('<>:"|?*')
_WINDOWS_RESERVED_NAMES = {
    "CON", "PRN", "AUX", "NUL",
    *(f"COM{i}" for i in range(1, 10)),
    *(f"LPT{i}" for i in range(1, 10)),
}


def portable_filename_problem(name: str) -> str:
    """返回跨平台文件名的阻断原因；没问题时返回空串。"""
    stripped = name.strip()
    if not stripped:
        return "文件名不能为空。"
    if stripped in (".", ".."):
        return "换个正常的文件名。"
    if "/" in stripped or "\\" in stripped:
        return "文件名里不能带「/」或「\\」。"
    if any(ch in _WINDOWS_BAD_CHARS for ch in stripped):
        return "文件名里不能带 < > : \" | ? * 这些字符（Windows 不允许）。"
    if any(ord(ch) < 32 for ch in stripped):
        return "文件名里不能带控制字符。"
    if stripped.endswith(" ") or stripped.endswith("."):
        return "文件名不能以空格或「.」结尾（Windows 上会被自动去掉）。"
    stem = stripped.split(".")[0].strip().upper()
    if stem in _WINDOWS_RESERVED_NAMES:
        return "这个文件名在 Windows 上是系统保留名，换一个名字。"
    return ""


def human_size(size: int) -> str:
    if size is None:
        return "—"
    units = ("B", "KB", "MB", "GB", "TB")
    value = float(size)
    for unit in units:
        if value < 1024 or unit == units[-1]:
            if unit == "B":
                return f"{int(value)} B"
            return f"{value:.1f} {unit}"
        value /= 1024
    return f"{size} B"


def file_facts(path: str) -> dict:
    """返回展示用的事实；文件不存在时 exists=False。"""
    info = {
        "path": path, "exists": False, "size": "—", "mtime": "—",
        "size_bytes": None, "mtime_ts": None,
    }
    try:
        stat = os.stat(path)
    except OSError:
        return info
    info["exists"] = True
    info["size_bytes"] = stat.st_size
    info["size"] = human_size(stat.st_size)
    info["mtime_ts"] = stat.st_mtime
    info["mtime"] = datetime.fromtimestamp(stat.st_mtime).strftime(
        "%Y-%m-%d %H:%M:%S")
    return info


def files_look_similar(left: dict, right: dict) -> bool:
    """大小相同、修改时间很接近：判断不了是不是同一份。"""
    if not (left.get("exists") and right.get("exists")):
        return False
    if left.get("size_bytes") != right.get("size_bytes"):
        return False
    a, b = left.get("mtime_ts"), right.get("mtime_ts")
    return a is not None and b is not None and abs(a - b) <= SAME_FILE_TOLERANCE_SECONDS


def format_compare_summary(source: dict, existing: dict) -> str:
    if not existing.get("exists"):
        return "目标文件夹里没有找到同名文件；可以直接按预览继续。"
    if files_look_similar(source, existing):
        return ("两个文件的大小和修改时间很接近，可能内容相同。"
                "判断不了时，留在原处最安全。")
    if source.get("size_bytes") == existing.get("size_bytes"):
        return ("两个文件大小一样，但修改时间不同；看起来可能不是同一份。"
                "看不清时，留在原处最安全。")
    return ("两个文件大小不同，看起来不是同一份。"
            "仍不确定时，留在原处最安全。")


class ConflictDialog(QDialog):
    """同名文件对照与选择。测试可直接构造，不一定要 exec()。"""

    def __init__(self, *, source_path: str, existing_path: str,
                 planned_path: str, root: str, target_dirs,
                 current_dir_rel: str, current_filename: str,
                 taken_paths=(), parent=None):
        super().__init__(parent)
        self.setWindowTitle("处理同名文件")
        self.setModal(True)
        self.resize(760, 560)
        self.root = os.path.abspath(root) if root else root
        self.current_dir_rel = current_dir_rel or ""
        self.source_path = source_path
        self.existing_path = existing_path
        self.planned_path = planned_path
        self.source_facts = file_facts(source_path)
        self.existing_facts = file_facts(existing_path)
        self._taken = {os.path.normcase(str(p)) for p in taken_paths if p}
        self.action = ACTION_CANCEL
        self.new_filename = current_filename
        self.new_dir_rel = self.current_dir_rel
        self._build_ui(target_dirs, current_dir_rel, current_filename)

    # ---------- 构建界面 ----------

    def _build_ui(self, target_dirs, current_dir_rel, current_filename):
        outer = QVBoxLayout(self)
        outer.setContentsMargins(18, 16, 18, 14)
        outer.setSpacing(10)

        title = QLabel("目标文件夹已有同名文件")
        title.setStyleSheet(
            f"color:{PREVIEW_INK};font-size:18px;font-weight:700;")
        outer.addWidget(title)
        explain = QLabel(
            "这个文件整理过去时，目标文件夹里已经有一个同名的文件。"
            "先对照一下，再决定怎么处理。")
        explain.setWordWrap(True)
        explain.setStyleSheet(f"color:{PREVIEW_MUTED};font-size:12.5px;")
        outer.addWidget(explain)

        grid = QGridLayout()
        grid.setHorizontalSpacing(14)
        grid.setVerticalSpacing(6)
        headers = ("", "现在的位置", "目标文件夹里已有的文件")
        for column, text in enumerate(headers):
            label = QLabel(text)
            label.setStyleSheet(
                f"color:{MUTE};font-size:12px;font-weight:600;")
            grid.addWidget(label, 0, column)
        rows = (
            ("路径", self.source_facts["path"], self.existing_facts["path"]),
            ("大小", self.source_facts["size"], self.existing_facts["size"]),
            ("修改时间", self.source_facts["mtime"],
             self.existing_facts["mtime"]),
        )
        self.compare_labels = {}
        for row_index, (caption, left_text, right_text) in enumerate(rows, 1):
            cap = QLabel(caption)
            cap.setStyleSheet(f"color:{MUTE};font-size:12px;")
            grid.addWidget(cap, row_index, 0)
            for column, text in ((1, left_text), (2, right_text)):
                value = QLabel(str(text or "—"))
                value.setWordWrap(True)
                value.setTextInteractionFlags(
                    Qt.TextInteractionFlag.TextSelectableByMouse)
                value.setStyleSheet(
                    f"color:{PREVIEW_INK};font-size:12px;")
                grid.addWidget(value, row_index, column)
                self.compare_labels[(row_index, column)] = value
        outer.addLayout(grid)

        if not self.existing_facts["exists"]:
            planned_note = f"这次计划整理到：{self.planned_path}"
        else:
            planned_note = (
                f"这次计划整理到：{self.planned_path}\n"
                "同名文件不会被覆盖：计划会帮你改一个不重复的名字。")
        self.planned_label = QLabel(planned_note)
        self.planned_label.setWordWrap(True)
        self.planned_label.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextSelectableByMouse)
        self.planned_label.setStyleSheet(f"color:{PREVIEW_MUTED};font-size:12px;")
        outer.addWidget(self.planned_label)

        self.verdict_label = QLabel(
            format_compare_summary(self.source_facts, self.existing_facts))
        self.verdict_label.setWordWrap(True)
        self.verdict_label.setStyleSheet(
            f"color:{AMBER};background:{AMBER_BG};"
            f"border:1px solid {AMBER_LINE};border-radius:6px;"
            "padding:7px 10px;font-size:12.5px;")
        outer.addWidget(self.verdict_label)

        divider = QFrame_()
        divider.setStyleSheet(f"background:{PREVIEW_LINE};")
        divider.setFixedHeight(1)
        outer.addWidget(divider)

        dir_row = QHBoxLayout()
        dir_row.setSpacing(8)
        dir_caption = QLabel("整理到")
        dir_caption.setStyleSheet(f"color:{MUTE};font-size:12.5px;")
        dir_row.addWidget(dir_caption)
        self.dir_combo = QComboBox()
        self.dir_combo.setAccessibleName("整理到哪个文件夹")
        seen = []
        self._dir_values = []
        for value in (current_dir_rel, *target_dirs):
            key = os.path.normcase(str(value or ""))
            if not value or key in seen:
                continue
            seen.append(key)
            self._dir_values.append(value)
            self.dir_combo.addItem(
                str(value).replace("\\", "/").replace("/", " / "), value)
        current_index = 0
        for index, value in enumerate(self._dir_values):
            if os.path.normcase(str(value)) == os.path.normcase(
                    str(current_dir_rel or "")):
                current_index = index
                break
        self.dir_combo.setCurrentIndex(current_index)
        dir_row.addWidget(self.dir_combo, 1)
        outer.addLayout(dir_row)

        name_row = QHBoxLayout()
        name_row.setSpacing(8)
        name_caption = QLabel("整理后的文件名")
        name_caption.setStyleSheet(f"color:{MUTE};font-size:12.5px;")
        name_row.addWidget(name_caption)
        self.name_edit = QLineEdit(current_filename or "")
        self.name_edit.setAccessibleName("整理后的文件名")
        self.name_edit.setMinimumWidth(300)
        name_row.addWidget(self.name_edit, 1)
        outer.addLayout(name_row)

        self.error_label = QLabel("")
        self.error_label.setWordWrap(True)
        self.error_label.setStyleSheet(f"color:{RIBBON};font-size:12px;")
        self.error_label.hide()
        outer.addWidget(self.error_label)

        note = QLabel(
            "这里只改预览里的计划；确认预览并开始整理之后，文件才会移动。")
        note.setWordWrap(True)
        note.setStyleSheet(f"color:{PREVIEW_MUTED};font-size:12px;")
        outer.addWidget(note)
        outer.addStretch(1)

        buttons = QHBoxLayout()
        buttons.setSpacing(8)
        self.btn_keep = QPushButton("留在原处")
        self.btn_keep.setToolTip("这次不移动这个文件，也不进入执行批次")
        self.btn_keep.clicked.connect(self._on_keep)
        buttons.addWidget(self.btn_keep)
        buttons.addStretch(1)
        self.btn_cancel = QPushButton("取消")
        self.btn_cancel.clicked.connect(self.reject)
        buttons.addWidget(self.btn_cancel)
        self.btn_apply = QPushButton("按这个处理")
        self.btn_apply.setProperty("role", "primary")
        self.btn_apply.setDefault(True)
        self.btn_apply.clicked.connect(self._on_apply)
        buttons.addWidget(self.btn_apply)
        outer.addLayout(buttons)

        self.name_edit.textChanged.connect(self._refresh_validation)
        self.dir_combo.currentIndexChanged.connect(self._refresh_validation)
        self._refresh_validation()

    # ---------- 校验与结果 ----------

    def _current_dir(self) -> str:
        data = self.dir_combo.currentData()
        return str(data) if data else self.current_dir_rel

    def validation_error(self) -> str:
        if not file_facts(self.source_path)["exists"]:
            return ("现在的位置已经找不到这个文件，可能被移动或删除了；"
                    "请刷新预览后再处理。")
        name = self.name_edit.text().strip()
        problem = portable_filename_problem(name)
        if problem:
            return problem
        rel = os.path.join(self._current_dir(), name)
        normalized = os.path.normcase(rel)
        if normalized in self._taken:
            return "这批文件里已经有同名目标，换个名字或换一个去向。"
        if self.root and os.path.exists(os.path.join(self.root, rel)):
            return "这个位置已经有同名文件，换个名字或换一个去向。"
        return ""

    def _refresh_validation(self, *_):
        error = self.validation_error()
        if error:
            self.error_label.setText(error)
            self.error_label.show()
        else:
            self.error_label.hide()
        self.btn_apply.setEnabled(not error)

    def _on_keep(self):
        self.action = ACTION_KEEP
        self.accept()

    def _on_apply(self):
        if self.validation_error():
            self._refresh_validation()
            return
        self.action = ACTION_APPLY
        self.new_filename = self.name_edit.text().strip()
        self.new_dir_rel = self._current_dir()
        self.accept()

    def choice(self) -> dict:
        return {
            "action": self.action,
            "filename": self.new_filename,
            "dir_rel": self.new_dir_rel,
        }


def QFrame_():
    # 延迟导入，保持模块顶部的控件列表简单。
    from PySide6.QtWidgets import QFrame
    frame = QFrame()
    return frame
