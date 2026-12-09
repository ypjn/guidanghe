"""阶段 1 验收回归：歧义面板可用性、跳过防重选、候选目标路径、正文边界。

所有样本都由本脚本在临时目录生成，不使用真实资料。默认不联网。
"""

from __future__ import annotations

import hashlib
import errno
import os
import sys
import tempfile
import time
import traceback

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ["ARCHIVEBOX_APP_DIR"] = tempfile.mkdtemp(prefix="stage1fix_app_")
os.environ["ARCHIVEBOX_SCHEME_DIR"] = tempfile.mkdtemp(prefix="stage1fix_scheme_")
os.environ["ARCHIVEBOX_RECENT_FILE"] = tempfile.mktemp(prefix="stage1fix_recent_")

SRC = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, SRC)

from PySide6.QtCore import QMimeData, QPointF, Qt, QUrl  # noqa: E402
from PySide6.QtGui import QDropEvent  # noqa: E402
from PySide6.QtWidgets import QApplication, QDialog, QCheckBox  # noqa: E402

from classification_config import (  # noqa: E402
    MATCH_DIR_SCOPE, INNER_REPLACE, LongTermRule, default_config,
)
from content_extract import extract_contents  # noqa: E402
from planner import (  # noqa: E402
    MODE_BY_DIRECTION_SEMESTER, generate_plan, resolve_ambiguity,
)
from scanner import scan_directory, FileEntry  # noqa: E402
from storage import Storage  # noqa: E402
from executor import undo_latest_batch  # noqa: E402

_APP = None
_MAIN = None


def _scan_all_subdirs(window):
    """这些流程测试覆盖目录内部结构：显式要求连子文件夹一起扫描。"""
    check = window.include_subdirs_check
    check.blockSignals(True)
    check.setChecked(True)
    check.blockSignals(False)
    window._plan_scope = "space"
    return window


def app():
    global _APP, _MAIN
    if _APP is None:
        _APP = QApplication.instance() or QApplication([])
    if _MAIN is None:
        import main as main_module
        _MAIN = main_module
    return _APP


def root_dir() -> str:
    # 取 realpath：macOS 的 /var 是指向 /private/var 的符号链接，扫描与
    # 待整理清单都按真实路径比较，测试样本必须与之一致。
    return os.path.realpath(tempfile.mkdtemp(prefix="stage1fix_sample_"))


def write(root: str, rel: str, data, binary: bool = False) -> str:
    full = os.path.join(root, rel)
    parent = os.path.dirname(full)
    if parent:
        os.makedirs(parent, exist_ok=True)
    mode = "wb" if binary else "w"
    kwargs = {} if binary else {"encoding": "utf-8"}
    with open(full, mode, **kwargs) as handle:
        handle.write(data)
    return full


def sha256_file(path: str) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        while True:
            chunk = handle.read(65536)
            if not chunk:
                break
            digest.update(chunk)
    return digest.hexdigest()


def scan_root(root: str):
    return scan_directory(root, detect_project_roots=False)


def wait_for_plan(window, timeout: float = 15.0) -> bool:
    """等到 current_plan 有效且界面空闲（扫描 + 计划生成都结束）。"""
    deadline = time.time() + timeout
    qapp = QApplication.instance()
    while time.time() < deadline:
        qapp.processEvents()
        if (window.current_plan is not None and window._plan_valid
                and not window._plan_working and not window._working):
            return True
        time.sleep(0.02)
    return False


def wait_for_idle(window, timeout: float = 15.0) -> bool:
    deadline = time.time() + timeout
    qapp = QApplication.instance()
    while time.time() < deadline:
        qapp.processEvents()
        if not window._working and not window._plan_working:
            return True
        time.sleep(0.02)
    return False


class CheckSkipped(Exception):
    """环境不具备前提（例如无符号链接权限）：记为未测，不计入失败。"""


def _slash(p):
    return str(p).replace("\\", "/")


def _same_rel(a, b):
    """Windows 的 rel_path 用反斜杠，测试字面量用 /：比较前统一。"""
    return str(a).replace("\\", "/") == str(b).replace("\\", "/")


def item_by(plan, rel):
    for item in plan.items:
        if _same_rel(item.file.rel_path, rel):
            return item
    raise AssertionError(f"plan 中找不到 {rel}")


def _patch_msgboxes():
    """把 QMessageBox 的弹窗改成无操作，避免测试被模态框阻塞。"""
    real_info = _MAIN.QMessageBox.information
    real_warn = _MAIN.QMessageBox.warning
    real_crit = _MAIN.QMessageBox.critical
    _MAIN.QMessageBox.information = lambda *a, **k: None
    _MAIN.QMessageBox.warning = lambda *a, **k: None
    _MAIN.QMessageBox.critical = lambda *a, **k: None
    return real_info, real_warn, real_crit


def _restore_msgboxes(real):
    _MAIN.QMessageBox.information, _MAIN.QMessageBox.warning, _MAIN.QMessageBox.critical = real


# ======================== 各项检查 ========================

def check_ambiguity_panel_enabled_after_scan():
    """修复 1：扫描真正结束后，歧义面板三个控件必须可用。"""
    app()
    root = root_dir()
    write(root, "项目/AIGC/改选.md", "高等数学 极限 导数")
    write(root, "项目/AIGC/跳过.md", "高等数学 极限 导数")

    window = _MAIN.MainWindow()

    _scan_all_subdirs(window)
    try:
        window.path_edit.setText(root)
        window.on_scan()
        assert wait_for_plan(window), "等待计划生成超时"
        assert window.ambiguity_combo.isEnabled(), "ambiguity_combo 扫描后仍禁用"
        assert window.btn_ambiguity_apply.isEnabled(), "按所选归入 扫描后仍禁用"
        assert window.btn_ambiguity_skip.isEnabled(), "跳过保持原位 扫描后仍禁用"
    finally:
        if getattr(window, "_storage", None) is not None:
            window._storage.close()
        window.close()


def check_skipped_not_reselected_and_execute_undo():
    """修复 2：跳过的文件不能被批量/行内重新勾选；完整执行+撤销闭环。"""
    app()
    root = root_dir()
    write(root, "项目/AIGC/改选.md", "高等数学 极限 导数")
    write(root, "项目/AIGC/跳过.md", "高等数学 极限 导数")
    skip_src = os.path.join(root, "项目/AIGC/跳过.md")
    apply_src = os.path.join(root, "项目/AIGC/改选.md")
    before_skip = sha256_file(skip_src)
    before_apply = sha256_file(apply_src)

    window = _MAIN.MainWindow()

    _scan_all_subdirs(window)
    try:
        window.path_edit.setText(root)
        window.on_scan()
        assert wait_for_plan(window)

        plan = window.current_plan
        skip_item = item_by(plan, "项目/AIGC/跳过.md")
        apply_item = item_by(plan, "项目/AIGC/改选.md")

        # 跳过其中一条
        assert window.skip_ambiguity(skip_item.file.rel_path)
        assert skip_item.skipped is True
        assert skip_item.selected is False

        # 改选另一条（选候选 0，即当前项目方向）
        assert window.apply_ambiguity_choice(apply_item.file.rel_path, 0)
        assert apply_item.selected is True
        apply_target = os.path.join(root, apply_item.target_rel_path)

        # 点击「勾选看到的文件」：跳过的条目仍不能被勾上
        window._set_visible_checked(True)
        assert skip_item.selected is False, "批量勾选把已跳过条目重新纳入"
        assert skip_item.skipped is True

        # 「对调这些勾选」也不能把跳过的条目勾上
        window._set_visible_checked(None, invert=True)
        assert skip_item.selected is False, "对调勾选把已跳过条目重新纳入"
        # 改选那条本来已勾选，对调后取消；再点一次勾选看到的文件恢复
        window._set_visible_checked(True)
        assert skip_item.selected is False

        # 行内复选框手动勾跳过的条目：必须弹回未勾选
        row_skip = next(r for r, it in enumerate(plan.items)
                        if _same_rel(it.file.rel_path, "项目/AIGC/跳过.md"))
        cell = window.table.cellWidget(row_skip, 0)
        cb = cell.findChild(QCheckBox) if cell is not None else None
        assert cb is not None
        cb.setChecked(True)
        # stateChanged 信号由 setChecked 触发；处理事件后状态应弹回
        QApplication.instance().processEvents()
        assert skip_item.selected is False, "行内勾选把已跳过条目重新纳入"
        assert cb.isChecked() is False

        # ---- 确认框取消：目录不动 ----
        class RejectConfirm:
            def __init__(self, *a, **k):
                pass

            def exec(self):
                return QDialog.Rejected

        real_confirm = _MAIN.ExecuteConfirmDialog
        _MAIN.ExecuteConfirmDialog = RejectConfirm
        try:
            window.on_execute()
        finally:
            _MAIN.ExecuteConfirmDialog = real_confirm
        assert os.path.exists(skip_src) and sha256_file(skip_src) == before_skip
        assert os.path.exists(apply_src) and sha256_file(apply_src) == before_apply

        # ---- 确认执行 ----
        class AcceptConfirm:
            def __init__(self, *a, **k):
                pass

            def exec(self):
                return QDialog.Accepted

        msg_real = _patch_msgboxes()
        _MAIN.ExecuteConfirmDialog = AcceptConfirm
        try:
            window.on_execute()
            assert wait_for_idle(window), "执行未结束"
        finally:
            _MAIN.ExecuteConfirmDialog = real_confirm
            _restore_msgboxes(msg_real)

        # 跳过的文件仍在原路径、SHA 不变
        assert os.path.exists(skip_src), "跳过文件被移走"
        assert sha256_file(skip_src) == before_skip, "跳过文件内容被改"
        # 改选的文件落到预览目标
        assert os.path.exists(apply_target), "改选文件未落到目标"
        assert sha256_file(apply_target) == before_apply
        assert not os.path.exists(apply_src), "改选文件未从源路径移走"

        # ---- 撤销 ----
        storage = window._storage
        undo = undo_latest_batch(storage)
        assert undo.restored >= 1, undo
        assert os.path.exists(skip_src) and sha256_file(skip_src) == before_skip
        assert os.path.exists(apply_src) and sha256_file(apply_src) == before_apply
        assert not os.path.exists(apply_target)
    finally:
        if getattr(window, "_storage", None) is not None:
            window._storage.close()
        window.close()


def check_resolve_ambiguity_preserves_candidate_target():
    """修复 3：选中候选后 target_dir_rel 等于候选自己的 target_dir_rel。"""
    root = root_dir()
    write(root, "大二上/数据结构/说明.md", "高等数学 极限 导数")
    cfg = default_config()
    cfg.long_term_rules.append(LongTermRule(
        rule_id="lt-inner-replace", name="数据结构归项目-保留实验一",
        match_type=MATCH_DIR_SCOPE, source_path="大二上/数据结构",
        include_subdirs=True, direction="项目", category="数据项目",
        inner_mode=INNER_REPLACE, inner_path="保留/实验一",
    ))
    scan = scan_root(root)
    extraction = extract_contents(scan.files, root=root)
    plan = generate_plan(
        scan, MODE_BY_DIRECTION_SEMESTER, [], config=cfg,
        content_texts=extraction.texts, content_errors=extraction.errors,
    )
    item = item_by(plan, "大二上/数据结构/说明.md")
    assert item.ambiguity is not None, item.rule_applied
    cands = item.ambiguity["candidates"]
    # 候选 0 是当前（长期规则），目标带内部路径
    cand0_target = cands[0]["target_dir_rel"]
    assert _slash(cand0_target).endswith("保留/实验一"), cand0_target

    # 选候选 0：目标必须等于候选 0 的目标
    resolve_ambiguity(plan, item.file.rel_path, 0)
    assert item.target_dir_rel == cand0_target, (
        f"选中候选 0 后目标丢了内部层级：{item.target_dir_rel} != {cand0_target}")
    assert _slash(item.target_dir_rel).endswith("保留/实验一"), item.target_dir_rel

    # 重新构造一个计划，选正文关键词候选（候选 1）：目标是该候选自己的，
    # 不能带回长期规则的内部层级。
    scan2 = scan_root(root)
    ext2 = extract_contents(scan2.files, root=root)
    plan2 = generate_plan(
        scan2, MODE_BY_DIRECTION_SEMESTER, [], config=cfg,
        content_texts=ext2.texts, content_errors=ext2.errors,
    )
    item2 = item_by(plan2, "大二上/数据结构/说明.md")
    cands2 = item2.ambiguity["candidates"]
    # 找到正文关键词「高等数学」那个候选
    body_cand = next(c for c in cands2 if "高等数学" in c.get("evidence", ""))
    body_target = body_cand["target_dir_rel"]
    body_idx = cands2.index(body_cand)
    resolve_ambiguity(plan2, item2.file.rel_path, body_idx)
    assert item2.target_dir_rel == body_target, (
        f"选中正文候选后目标不对：{item2.target_dir_rel} != {body_target}")
    assert "保留/实验一" not in _slash(item2.target_dir_rel), (
        f"正文候选错误带回了长期规则内部层级：{item2.target_dir_rel}")


def check_content_no_escape_and_no_abs_path():
    """修复 4：正文读取不得越出整理空间，失败信息不带绝对路径。"""
    root = root_dir()
    write(root, "下载/笔记.md", "所选空间内的资料")
    scan = scan_root(root)

    # 扫描后、读取正文前，把该路径换成指向空间外的符号链接
    outside = tempfile.mkdtemp(prefix="stage1fix_outside_")
    outside_file = os.path.join(outside, "外部.md")
    with open(outside_file, "w", encoding="utf-8") as h:
        h.write("独立的外部笔记：蓝鲸观察值。")
    inside_path = os.path.join(root, "下载/笔记.md")
    os.remove(inside_path)
    try:
        os.symlink(outside_file, inside_path)
    except OSError as exc:
        if getattr(exc, "winerror", None) == 1314 or exc.errno == errno.EPERM:
            raise CheckSkipped("无法创建符号链接（Windows 需要开发者模式或管理员权限），本项未测")
        raise

    extraction = extract_contents(scan.files, root=root)
    text = extraction.texts.get("下载/笔记.md", "")
    assert "蓝鲸观察值" not in text, f"外部内容进入了正文：{text!r}"
    # 外部文件字节不变
    with open(outside_file, "r", encoding="utf-8") as h:
        assert h.read() == "独立的外部笔记：蓝鲸观察值。"

    # 读取失败（PermissionError）：错误信息不含绝对路径
    root2 = root_dir()
    blocked = write(root2, "下载/无权限.md", "打不开")
    scan2 = scan_root(root2)          # 先扫描（此时文件可读）
    entry = scan2.files[0]
    os.chmod(blocked, 0)               # 再去掉读权限，模拟读取失败
    try:
        got = extract_contents([entry], root=root2)
    finally:
        os.chmod(blocked, 0o600)
    err = got.errors.get("下载/无权限.md", "")
    if hasattr(os, "geteuid") and os.geteuid() != 0:
        assert "无法读取正文" in err, err
        # 绝对路径（root2 或 blocked 的目录）不能出现在错误里
        assert root2 not in err, f"错误信息含绝对路径：{err!r}"
        assert os.path.dirname(blocked) not in err, (
            f"错误信息含绝对路径目录：{err!r}")


def wait_for_new_plan(window, old_plan, timeout: float = 25.0) -> bool:
    """等新版面替换旧计划（新扫描 + 新计划都结束）。"""
    deadline = time.time() + timeout
    qapp = QApplication.instance()
    while time.time() < deadline:
        qapp.processEvents()
        plan = window.current_plan
        if (plan is not None and plan is not old_plan and window._plan_valid
                and not window._plan_working and not window._working):
            return True
        time.sleep(0.02)
    return False


def check_mixed_drop_keeps_skipped_in_new_plan():
    """已跳过文件与新增文件一起拖入：新预览仍保持跳过，只勾选新增文件。"""
    app()
    root = root_dir()
    write(root, "项目/AIGC/跳过.md", "高等数学 极限 导数")
    os.makedirs(os.path.join(root, "下载"), exist_ok=True)
    skip_src = os.path.join(root, "项目/AIGC/跳过.md")
    added_src = os.path.join(root, "下载/新增.md")
    before_skip = sha256_file(skip_src)

    window = _MAIN.MainWindow()

    _scan_all_subdirs(window)
    try:
        window.path_edit.setText(root)
        window.on_scan()
        assert wait_for_plan(window), "等待计划生成超时"
        old_plan = window.current_plan
        old_skip = item_by(old_plan, "项目/AIGC/跳过.md")
        assert window.skip_ambiguity(old_skip.file.rel_path)
        old_item = item_by(old_plan, "项目/AIGC/跳过.md")
        assert old_item.skipped is True and old_item.selected is False

        # 扫描之后才新建的文件，再和已跳过文件一起拖入
        write(root, "下载/新增.md", "高等数学 极限 导数")
        before_added = sha256_file(added_src)
        _drop_path(window, skip_src, added_src)
        assert wait_for_new_plan(window, old_plan), "新预览未替换旧计划"

        plan = window.current_plan
        skip_item = item_by(plan, "项目/AIGC/跳过.md")
        added_item = item_by(plan, "下载/新增.md")
        # 跳过文件在新预览里仍保持跳过，且不再要求确认歧义
        assert skip_item.skipped is True, "新计划丢了跳过标记"
        assert skip_item.selected is False, "跳过文件被重新勾选"
        assert getattr(skip_item, "ambiguity", None) is None, "跳过文件歧义未清空"
        row = next(r for r, it in enumerate(plan.items) if it is skip_item)
        cell = window.table.cellWidget(row, 0)
        cb = cell.findChild(QCheckBox) if cell is not None else None
        assert cb is not None and cb.isChecked() is False, "跳过文件复选框被勾上"
        # 新增文件已勾选，且没有未确认歧义
        assert added_item.selected is True, "新增文件未勾选"
        assert getattr(added_item, "ambiguity", None) is None, "新增文件存在歧义"
        # 歧义面板不再要求确认跳过文件
        assert getattr(window, "_ambiguity_item", None) is None, (
            f"歧义面板仍停在 {window._ambiguity_item}")
        assert window.btn_ambiguity_apply.isEnabled() is False

        # 「开始整理」不再弹未确认歧义
        warnings = []
        real_warn = _MAIN.QMessageBox.warning
        real_info = _MAIN.QMessageBox.information
        _MAIN.QMessageBox.warning = lambda *a, **k: warnings.append(a[2] if len(a) > 2 else "")
        _MAIN.QMessageBox.information = (
            lambda *a, **k: warnings.append(a[2] if len(a) > 2 else ""))

        class RejectConfirm:
            def __init__(self, *a, **k):
                pass

            def exec(self):
                return QDialog.Rejected

        real_confirm = _MAIN.ExecuteConfirmDialog
        _MAIN.ExecuteConfirmDialog = RejectConfirm
        try:
            window.on_execute()
        finally:
            _MAIN.ExecuteConfirmDialog = real_confirm
        assert not any("未确认的歧义" in str(m) for m in warnings), warnings
        # 取消确认时两个源文件都不动
        assert os.path.exists(skip_src) and sha256_file(skip_src) == before_skip
        assert os.path.exists(added_src) and sha256_file(added_src) == before_added

        # ---- 确认执行 ----
        class AcceptConfirm:
            def __init__(self, *a, **k):
                pass

            def exec(self):
                return QDialog.Accepted

        _MAIN.ExecuteConfirmDialog = AcceptConfirm
        try:
            window.on_execute()
            assert wait_for_idle(window), "执行未结束"
        finally:
            _MAIN.ExecuteConfirmDialog = real_confirm
            _MAIN.QMessageBox.warning = real_warn
            _MAIN.QMessageBox.information = real_info

        assert os.path.exists(skip_src), "已跳过文件被移走"
        assert sha256_file(skip_src) == before_skip, "已跳过文件内容被改"
        added_target = os.path.join(root, added_item.target_rel_path)
        assert os.path.exists(added_target), "新增文件未落到目标"
        assert sha256_file(added_target) == before_added
        assert not os.path.exists(added_src)

        storage = window._storage
        batch = storage.get_latest_batch()
        actions = storage.get_actions(batch.batch_id)
        moved = [a for a in actions if a.status == "moved"]
        assert len(moved) == 1, [(a.source_rel, a.status) for a in actions]
        assert _same_rel(moved[0].source_rel, "下载/新增.md"), moved[0].source_rel

        # ---- 撤销 ----
        undo = undo_latest_batch(storage)
        assert undo.restored >= 1, undo
        assert os.path.exists(added_src), "撤销未恢复新增文件"
        assert sha256_file(added_src) == before_added
        assert os.path.exists(skip_src) and sha256_file(skip_src) == before_skip
        assert not os.path.exists(added_target)
    finally:
        if getattr(window, "_storage", None) is not None:
            window._storage.close()
        window.close()


def _drop_path(window, *paths):
    """用真实 QDropEvent 把文件拖回主窗口（与验收探针同一入口）。"""
    mime = QMimeData()
    mime.setUrls([QUrl.fromLocalFile(p) for p in paths])
    event = QDropEvent(
        QPointF(20.0, 20.0), Qt.CopyAction, mime,
        Qt.LeftButton, Qt.NoModifier)
    window.dropEvent(event)


def check_dropped_skipped_stays_in_place():
    """拖回已跳过文件：不重新勾选，执行后保持原位，批次里没有 moved 记录。"""
    app()
    root = root_dir()
    write(root, "项目/AIGC/改选.md", "高等数学 极限 导数")
    write(root, "项目/AIGC/跳过.md", "高等数学 极限 导数")
    skip_src = os.path.join(root, "项目/AIGC/跳过.md")
    apply_src = os.path.join(root, "项目/AIGC/改选.md")
    before = {p: sha256_file(p) for p in (skip_src, apply_src)}

    window = _MAIN.MainWindow()

    _scan_all_subdirs(window)
    try:
        window.path_edit.setText(root)
        window.on_scan()
        assert wait_for_plan(window), "等待计划生成超时"
        plan = window.current_plan
        skip_item = item_by(plan, "项目/AIGC/跳过.md")
        apply_item = item_by(plan, "项目/AIGC/改选.md")

        # 先跳过一条，再改选另一条（改选后应保持勾选）
        assert window.skip_ambiguity(skip_item.file.rel_path)
        assert window.apply_ambiguity_choice(apply_item.file.rel_path, 0)
        assert apply_item.selected is True
        assert apply_item.direction == "项目", apply_item.direction
        assert skip_item.selected is False and skip_item.skipped is True

        # 把同一个已跳过文件拖回窗口
        _drop_path(window, skip_src)
        QApplication.instance().processEvents()

        assert skip_item.selected is False, "拖放把已跳过条目重新勾选"
        assert skip_item.skipped is True, "拖放清掉了跳过标记"
        row = next(r for r, it in enumerate(plan.items) if it is skip_item)
        cell = window.table.cellWidget(row, 0)
        cb = cell.findChild(QCheckBox) if cell is not None else None
        assert cb is not None and cb.isChecked() is False, "行内复选框被勾上"
        assert apply_item.selected is True, "拖放取消了已改选文件的勾选"
        assert "已跳过" in window.statusBar().currentMessage(), (
            window.statusBar().currentMessage())

        # ---- 确认框取消：整个目录不动 ----
        class RejectConfirm:
            def __init__(self, *a, **k):
                pass

            def exec(self):
                return QDialog.Rejected

        real_confirm = _MAIN.ExecuteConfirmDialog
        _MAIN.ExecuteConfirmDialog = RejectConfirm
        try:
            window.on_execute()
        finally:
            _MAIN.ExecuteConfirmDialog = real_confirm
        for path in (skip_src, apply_src):
            assert os.path.exists(path) and sha256_file(path) == before[path]

        # ---- 确认执行 ----
        class AcceptConfirm:
            def __init__(self, *a, **k):
                pass

            def exec(self):
                return QDialog.Accepted

        msg_real = _patch_msgboxes()
        _MAIN.ExecuteConfirmDialog = AcceptConfirm
        try:
            window.on_execute()
            assert wait_for_idle(window), "执行未结束"
        finally:
            _MAIN.ExecuteConfirmDialog = real_confirm
            _restore_msgboxes(msg_real)

        # 跳过的文件仍在原路径、SHA 不变
        assert os.path.exists(skip_src), "已跳过文件被移走"
        assert sha256_file(skip_src) == before[skip_src], "已跳过文件内容被改"
        # 已改选文件落到预览目标
        apply_target = os.path.join(root, apply_item.target_rel_path)
        assert os.path.exists(apply_target), "已改选文件未落到目标"
        assert sha256_file(apply_target) == before[apply_src]
        assert not os.path.exists(apply_src)

        # 批次明细：只有改选文件是 moved，跳过文件没有记录
        storage = window._storage
        batch = storage.get_latest_batch()
        assert batch is not None
        actions = storage.get_actions(batch.batch_id)
        moved = [a for a in actions if a.status == "moved"]
        assert len(moved) == 1, [(a.source_rel, a.status) for a in actions]
        assert _same_rel(moved[0].source_rel, "项目/AIGC/改选.md"), moved[0].source_rel
        assert not any(_same_rel(a.source_rel, "项目/AIGC/跳过.md") for a in actions), (
            [(a.source_rel, a.status) for a in actions])

        # ---- 撤销：两条都回到执行前的路径与 SHA ----
        undo = undo_latest_batch(storage)
        assert undo.restored >= 1, undo
        for path in (skip_src, apply_src):
            assert os.path.exists(path), path
            assert sha256_file(path) == before[path], path
        assert not os.path.exists(apply_target)
    finally:
        if getattr(window, "_storage", None) is not None:
            window._storage.close()
        window.close()


CHECKS = [
    ("扫描后歧义面板可用", check_ambiguity_panel_enabled_after_scan),
    ("跳过不被重选 + 执行撤销闭环", check_skipped_not_reselected_and_execute_undo),
    ("候选目标路径完整保留", check_resolve_ambiguity_preserves_candidate_target),
    ("正文不越界且错误无绝对路径", check_content_no_escape_and_no_abs_path),
    ("拖回已跳过文件仍保持原位", check_dropped_skipped_stays_in_place),
    ("混合拖入后跳过文件仍跳过", check_mixed_drop_keeps_skipped_in_new_plan),
]


def main() -> int:
    failures = []
    skipped = []
    for name, func in CHECKS:
        try:
            func()
        except CheckSkipped as exc:
            skipped.append((name, exc))
            print(f"SKIP {name}: {exc}")
        except Exception as exc:  # noqa: BLE001
            failures.append((name, exc))
            print(f"FAIL {name}: {type(exc).__name__}: {exc}")
            traceback.print_exc()
        else:
            print(f"PASS {name}")
    passed = len(CHECKS) - len(failures) - len(skipped)
    print(f"合计 {len(CHECKS)} 项：通过 {passed} / 未通过 {len(failures)} / 未测 {len(skipped)}")
    return 0 if not failures else 1


if __name__ == "__main__":
    sys.exit(main())


# ---- 接入 unittest：把本文件当黑盒脚本执行，退出码即结论（见 tests/_legacy_case.py）----
try:
    from ._legacy_case import LegacyScriptCase as _LegacyScriptCase
except ImportError:  # 直接执行本文件时没有包上下文
    from _legacy_case import LegacyScriptCase as _LegacyScriptCase


class ScriptTests(_LegacyScriptCase):
    script = __file__
