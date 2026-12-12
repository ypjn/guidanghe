"""自查补测：新手主线的黑盒安全边界。

目标：
1. 预览阶段绝不移动文件、不创建目标目录（计划只是计划）。
2. 冲突改名后真正执行时写的是唯一名，原目标文件不动。
3. 结果框能打开整理后的文件夹，批次按去向查看能分成「已移动」。
4. 悬停 1 秒的完整路径提示按「现在」重算屏幕坐标。
"""

from __future__ import annotations

import hashlib
import os
import sys
import tempfile
import time
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QPoint  # noqa: E402
from PySide6.QtWidgets import QApplication, QMessageBox  # noqa: E402

import main as main_mod  # noqa: E402

try:
    from ._paths import rel as norm_path
except ImportError:  # 直接执行本文件时没有包上下文
    from _paths import rel as norm_path


def _wait_until(predicate, app, timeout=20.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        app.processEvents()
        if predicate():
            return True
        time.sleep(0.02)
    app.processEvents()
    return predicate()


def _snapshot(root):
    """目录快照：相对路径 + 文件内容哈希（用来断言预览阶段什么都没动）。"""
    result = {}
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames.sort()
        rel_dir = os.path.relpath(dirpath, root)
        result[rel_dir + "/"] = "dir"
        for name in sorted(filenames):
            path = os.path.join(dirpath, name)
            with open(path, "rb") as handle:
                digest = hashlib.sha256(handle.read()).hexdigest()
            result[os.path.relpath(path, root)] = digest
    return result


class FirstUseSafetyTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        os.environ["ARCHIVEBOX_APP_DIR"] = tempfile.mkdtemp(
            prefix="archivebox_safety_app_")
        os.environ["ARCHIVEBOX_LOG_DIR"] = os.path.join(
            os.environ["ARCHIVEBOX_APP_DIR"], "logs")
        os.makedirs(os.environ["ARCHIVEBOX_LOG_DIR"], exist_ok=True)
        self.root = tempfile.mkdtemp(prefix="archivebox_safety_")
        for rel, text in (
                ("课程资料/高数/笔记.pdf", "高数笔记"),
                ("课程资料/高数/复习提纲.pdf", "提纲"),
                ("随手记.txt", "随手记")):
            path = os.path.join(self.root, rel)
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, "w", encoding="utf-8") as handle:
                handle.write(text)
        self.window = main_mod.MainWindow()
        self.window.resize(1280, 800)
        self.window.show()
        self.app.processEvents()

    def tearDown(self):
        self.window.close()
        self.window.deleteLater()
        self.app.processEvents()

    def _load_plan(self, *, include_subdirs=False):
        """走真实链路：选目录 → on_scan → 自动生成预览（带范围守卫）。"""
        window = self.window
        window.path_edit.setText(self.root)
        window.btn_scan.setEnabled(True)
        self.assertTrue(window._reset_for_new_dir(self.root))
        self.assertFalse(window.scan_subfolders.isChecked())
        if include_subdirs:
            window.scan_subfolders.click()
        self.assertTrue(window.on_scan(), "扫描没有启动")
        ready = _wait_until(
            lambda: window.current_plan is not None and window._plan_valid,
            self.app, timeout=30.0)
        self.assertTrue(ready, "扫描/预览没有在 30 秒内完成")
        window._update_button_states()
        self.app.processEvents()
        return window.current_plan

    def test_preview_never_moves_files_or_creates_targets(self):
        """预览、折叠、筛选、取消勾选之后，磁盘必须和扫描前一模一样。"""
        plan = self._load_plan()
        before = _snapshot(self.root)
        self.assertGreater(plan.total, 0)
        # 折叠一个分组 + 筛选 + 取消一行勾选
        self.window._set_all_groups_collapsed(True)
        self.window.plan_search.setText("笔记")
        self.app.processEvents()
        if plan.items:
            self.window.table.cellWidget(0, 0).findChild(
                main_mod.QCheckBox).setChecked(False)
        self.app.processEvents()
        self.assertEqual(_snapshot(self.root), before)
        self.assertFalse(os.path.exists(os.path.join(self.root, main_mod.TARGET_ROOT)))

    def test_default_scan_cancel_confirm_and_undo_from_reopened_home(self):
        """顶层移动与撤销不触碰已有课程文件，重开能从首页恢复。"""
        def files():
            return {path: digest for path, digest in _snapshot(self.root).items()
                    if digest != "dir" and not path.startswith(".organizer" + os.sep)}

        with open(os.path.join(self.root, "高等数学-第一章笔记.txt"), "w", encoding="utf-8") as f:
            f.write("极限与导数")
        before = files()
        window = self.window
        self.assertTrue(window._open_recent_space(self.root))
        self.assertTrue(window.on_scan())
        self.assertTrue(_wait_until(
            lambda: window._plan_valid and not window.task.busy, self.app))
        self.assertEqual(window.current_plan.total, 2)
        for item in window.current_plan.items:
            item.selected = "高等数学" in item.file.rel_path
        window._update_button_states()
        with mock.patch.object(main_mod.ExecuteConfirmDialog, "exec",
                               side_effect=[main_mod.QDialog.Rejected, main_mod.QDialog.Accepted]), \
                mock.patch.object(QMessageBox, "warning") as warning, \
                mock.patch.object(QMessageBox, "critical") as critical:
            window.on_execute()
            self.assertEqual(files(), before)
            self.assertFalse(os.path.exists(os.path.join(self.root, main_mod.TARGET_ROOT)))
            window.on_execute()
            self.assertTrue(_wait_until(lambda: not window.task.busy, self.app))
            warning.assert_not_called()
            critical.assert_not_called()
        self.assertEqual(window.home_empty_subtitle.text(), "已移动 1 个文件，1 个留在原处。")
        self.assertTrue(window.btn_home_undo.isVisible())
        after = files()
        self.assertEqual(sorted(after.values()), sorted(before.values()))
        self.assertEqual(set(before) - set(after), {"高等数学-第一章笔记.txt"})
        window._execute_result_box.close()
        window.close()
        window.deleteLater()
        self.app.processEvents()
        self.window = window = main_mod.MainWindow()
        window.show()
        self.app.processEvents()
        self.assertTrue(window.btn_home_recent.isVisible())
        self.assertFalse(window.btn_home_undo.isVisible())
        window.btn_home_recent.click()
        self.assertTrue(window.btn_home_undo.isVisible())
        self.assertFalse(window.btn_home_open_result.isVisible())

        def confirm_undo(box):
            return next(button for button in box.buttons() if button.text() == "撤销")

        with mock.patch.object(QMessageBox, "exec"), \
                mock.patch.object(QMessageBox, "clickedButton", confirm_undo), \
                mock.patch.object(QMessageBox, "information"), \
                mock.patch.object(QMessageBox, "warning") as warning:
            window.btn_home_undo.click()
            self.assertTrue(_wait_until(lambda: not window.task.busy, self.app))
            warning.assert_not_called()
        self.assertEqual(files(), before)
        self.assertFalse(window.btn_home_undo.isVisible())

    def _load_conflicted_plan(self):
        """先按真实流程出一版预览，再把它的真实目标位置占住，重扫得到冲突。"""
        # 同名冲突的两个 PDF 放在课程子目录，需明确选择包含子文件夹。
        plan = self._load_plan(include_subdirs=True)
        item = next(i for i in plan.items
                    if i.file.rel_path.endswith("笔记.pdf"))
        existing = os.path.join(self.root, item.target_rel_path)
        os.makedirs(os.path.dirname(existing), exist_ok=True)
        with open(existing, "w", encoding="utf-8") as handle:
            handle.write("目标里原有的旧笔记")
        window = self.window
        self.assertTrue(window.on_scan(), "重新扫描没有启动")
        ready = _wait_until(
            lambda: window.current_plan is not None and window._plan_valid
            and window.current_plan.root == self.root,
            self.app, timeout=30.0)
        self.assertTrue(ready, "重扫后的预览没有生成")
        return window.current_plan, existing

    def test_execute_uses_unique_name_and_keeps_existing_file(self):
        """有同名文件时执行：源文件移到 (1) 名，原有目标文件内容不变。"""
        plan, existing = self._load_conflicted_plan()
        conflicted = [i for i in plan.items if i.conflict_with_existing]
        self.assertTrue(conflicted, "测试数据应该产生一个同名冲突")
        item = conflicted[0]
        planned_rel = item.target_rel_path
        source_path = item.file.abs_path

        class _AutoAccept:
            def __init__(self, *args, **kwargs):
                pass

            def exec(self):
                return main_mod.QDialog.DialogCode.Accepted

        # 范围核对是异步的：补丁必须一直生效到执行结束，否则核对失败时的
        # 模态警告框会把离屏测试卡死。
        with mock.patch.object(main_mod, "ExecuteConfirmDialog", _AutoAccept), \
                mock.patch.object(main_mod.QMessageBox, "information"), \
                mock.patch.object(main_mod.QMessageBox, "warning"), \
                mock.patch.object(main_mod.QMessageBox, "critical"):
            self.window.on_execute()
            self.app.processEvents()
            moved = _wait_until(
                lambda: not self.window.task.busy
                and getattr(self.window, "_execute_result_box", None) is not None,
                self.app, timeout=30.0)
        self.assertTrue(moved, "整理没有在 30 秒内结束")
        planned_path = os.path.join(self.root, planned_rel)
        self.assertNotEqual(os.path.normcase(planned_path),
                            os.path.normcase(existing))
        self.assertTrue(os.path.exists(planned_path))
        self.assertFalse(os.path.exists(source_path))
        with open(existing, encoding="utf-8") as handle:
            self.assertEqual(handle.read(), "目标里原有的旧笔记")
        # 结果框：能打开整理后的文件夹，也能按去向查看这批文件
        labels = [b.text() for b in
                  self.window._execute_result_box.buttons()]
        self.assertIn("打开整理后的文件夹", labels)
        self.assertIn("查看这批文件", labels)

    def test_hover_tip_position_is_recomputed_after_window_moves(self):
        """悬停提示的屏幕坐标要按显示那一刻计算，窗口移动后不能弹回旧位置。"""
        self._load_plan()
        window = self.window
        row = 0
        window.move(60, 80)
        self.app.processEvents()
        index = window.table.model().index(row, 1)
        local = window.table.visualRect(index).center()
        item = window._item_for_table_row(row)
        self.assertIsNotNone(item)
        text = window._hover_path_text(item, 1)
        window._hover_tip_key = (row, 1, text)
        window._hover_tip_local = local
        recorded = []
        with mock.patch.object(main_mod.QToolTip, "showText",
                               side_effect=lambda pos, *a, **k: recorded.append(pos)):
            window._show_hover_path_tip()
        self.assertEqual(len(recorded), 1)
        expected = window.table.viewport().mapToGlobal(local + QPoint(14, 18))
        self.assertEqual(recorded[0], expected)
        self.assertIn(norm_path(os.path.dirname(item.file.abs_path)),
                      norm_path(text.replace("\n", "")))


if __name__ == "__main__":
    unittest.main()
