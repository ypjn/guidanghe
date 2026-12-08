"""第一批细节②：同名文件在所在行处理。

要求：冲突就在所在行处理（「目标文件夹已有同名文件」「查看两个文件」）；
在同一上下文对照位置、大小、修改时间；差异看不清也默认让源文件留原处；
可改名称或去向，确认预览后才移动。
"""

from __future__ import annotations

import os
import sys
import tempfile
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtGui import QGuiApplication  # noqa: E402
from PySide6.QtWidgets import (  # noqa: E402
    QApplication, QCheckBox, QLabel, QPushButton,
)

from conflict_dialog import (  # noqa: E402
    ACTION_APPLY, ACTION_CANCEL, ACTION_KEEP, ConflictDialog, file_facts,
    files_look_similar, format_compare_summary, human_size,
)

try:
    from ._paths import display
except ImportError:  # 直接执行本文件时没有包上下文
    from _paths import display


class ConflictDialogTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.root = tempfile.mkdtemp(prefix="archivebox_conflict_dialog_")
        self.dir_rel = "_已整理/未分类课程/文档"
        os.makedirs(os.path.join(self.root, self.dir_rel), exist_ok=True)
        self.source = os.path.join(self.root, "课程资料", "高数", "笔记.pdf")
        os.makedirs(os.path.dirname(self.source), exist_ok=True)
        with open(self.source, "w", encoding="utf-8") as handle:
            handle.write("新高数笔记")
        self.existing = os.path.join(
            self.root, self.dir_rel, "笔记.pdf")
        with open(self.existing, "w", encoding="utf-8") as handle:
            handle.write("旧笔记内容更长一些")
        self.planned = os.path.join(
            self.root, self.dir_rel, "笔记 (1).pdf")

    def _dialog(self, **kwargs):
        options = dict(
            source_path=self.source,
            existing_path=self.existing,
            planned_path=self.planned,
            root=self.root,
            target_dirs=[self.dir_rel, "_已整理/照片"],
            current_dir_rel=self.dir_rel,
            current_filename="笔记 (1).pdf",
        )
        options.update(kwargs)
        return ConflictDialog(**options)

    def test_compare_shows_both_sides(self):
        dialog = self._dialog()
        self.assertEqual(dialog.compare_labels[(1, 1)].text(), self.source)
        self.assertEqual(dialog.compare_labels[(1, 2)].text(), self.existing)
        self.assertEqual(dialog.compare_labels[(2, 1)].text(),
                         human_size(os.path.getsize(self.source)))
        self.assertIn("笔记 (1).pdf", dialog.planned_label.text())
        self.assertIn("大小不同", dialog.verdict_label.text())
        dialog.deleteLater()

    def test_similar_files_verdict_is_cautious(self):
        stamp = 1700000000
        os.utime(self.source, (stamp, stamp))
        os.utime(self.existing, (stamp + 1, stamp + 1))
        with open(self.existing, "w", encoding="utf-8") as handle:
            handle.write("新高数笔记")
        os.utime(self.source, (stamp, stamp))
        os.utime(self.existing, (stamp + 1, stamp + 1))
        left, right = file_facts(self.source), file_facts(self.existing)
        self.assertTrue(files_look_similar(left, right))
        self.assertIn("很接近", format_compare_summary(left, right))
        dialog = self._dialog()
        self.assertIn("留在原处最安全", dialog.verdict_label.text())
        dialog.deleteLater()

    def test_validation_rules(self):
        dialog = self._dialog()
        dialog.name_edit.setText("")
        self.assertIn("不能为空", dialog.validation_error())
        dialog.name_edit.setText("..")
        self.assertIn("正常的文件名", dialog.validation_error())
        dialog.name_edit.setText("a/b.pdf")
        self.assertIn("不能带", dialog.validation_error())

        taken_name = "占位.pdf"
        taken_dialog = self._dialog(
            taken_paths=[os.path.join(self.dir_rel, taken_name)])
        taken_dialog.name_edit.setText(taken_name)
        self.assertIn("这批文件里已经有同名目标",
                      taken_dialog.validation_error())
        taken_dialog.deleteLater()

        on_disk_name = "已存在.pdf"
        with open(os.path.join(self.root, self.dir_rel, on_disk_name),
                  "w", encoding="utf-8") as handle:
            handle.write("disk")
        dialog.name_edit.setText(on_disk_name)
        self.assertIn("已经有同名文件", dialog.validation_error())
        self.assertFalse(dialog.btn_apply.isEnabled())

        dialog.name_edit.setText("笔记-重命名.pdf")
        self.assertEqual(dialog.validation_error(), "")
        self.assertTrue(dialog.btn_apply.isEnabled())
        dialog.deleteLater()

    def test_choice_keep_apply_and_cancel(self):
        dialog = self._dialog()
        dialog.btn_keep.click()
        self.assertEqual(dialog.action, ACTION_KEEP)
        dialog.deleteLater()

        dialog = self._dialog()
        dialog.name_edit.setText("笔记-重命名.pdf")
        dialog.dir_combo.setCurrentIndex(
            dialog.dir_combo.findData("_已整理/照片"))
        dialog.btn_apply.click()
        self.assertEqual(dialog.action, ACTION_APPLY)
        self.assertEqual(dialog.choice()["filename"], "笔记-重命名.pdf")
        self.assertEqual(dialog.choice()["dir_rel"], "_已整理/照片")
        dialog.deleteLater()

        dialog = self._dialog()
        dialog.reject()
        self.assertEqual(dialog.action, ACTION_CANCEL)
        dialog.deleteLater()

    def test_portable_filename_rules(self):
        """改名要落到磁盘：Windows 不允许的写法提前挡住，别等执行时才失败。"""
        dialog = self._dialog()
        for name, keyword in (
                ("笔记:新.pdf", "Windows"),
                ("笔记*新.pdf", "Windows"),
                ("笔记.", "结尾"),
                ("CON.pdf", "保留名"),
        ):
            dialog.name_edit.setText(name)
            self.assertIn(keyword, dialog.validation_error())
            self.assertFalse(dialog.btn_apply.isEnabled())
        dialog.name_edit.setText("笔记-正常.pdf")
        self.assertEqual(dialog.validation_error(), "")
        dialog.deleteLater()

    def test_missing_source_is_reported(self):
        dialog = self._dialog(
            source_path=os.path.join(self.root, "课程资料", "高数", "没了.pdf"))
        self.assertIn("找不到这个文件", dialog.validation_error())
        self.assertFalse(dialog.btn_apply.isEnabled())
        dialog.deleteLater()

    def test_dir_options_are_readable(self):
        dialog = self._dialog()
        texts = [display(dialog.dir_combo.itemText(i))
                 for i in range(dialog.dir_combo.count())]
        self.assertEqual(texts[0], display("_已整理 / 未分类课程 / 文档"))
        self.assertIn(display("_已整理 / 照片"), texts)
        self.assertEqual(len(texts), 2)  # 当前目录只出现一次
        dialog.deleteLater()


class WindowConflictTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        import main
        self.main = main
        self.root = tempfile.mkdtemp(prefix="archivebox_conflict_")
        for rel, text in (
                ("课程资料/高数/笔记.pdf", "高数笔记"),
                ("课程资料/高数/复习提纲.pdf", "提纲"),
                ("随手记.txt", "随手记")):
            path = os.path.join(self.root, rel)
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, "w", encoding="utf-8") as handle:
                handle.write(text)
        existing = os.path.join(
            self.root, "_已整理/未分类课程/文档/笔记.pdf")
        os.makedirs(os.path.dirname(existing), exist_ok=True)
        with open(existing, "w", encoding="utf-8") as handle:
            handle.write("目标里已经有的旧笔记，内容更长一些")
        self.window = main.MainWindow()
        self.window.resize(1280, 800)
        self.window.show()
        self.app.processEvents()

    def tearDown(self):
        self.window.close()
        self.window.deleteLater()
        self.app.processEvents()

    def _load_conflict_plan(self):
        from scanner import scan_directory
        from planner import generate_plan
        window = self.window
        window.path_edit.setText(self.root)
        window.btn_scan.setEnabled(True)
        self.assertTrue(window._reset_for_new_dir(self.root))
        result = scan_directory(self.root)
        plan = generate_plan(result, window.mode, window.rules)
        for item in plan.items:
            item.selected = True
        window.scan_result = result
        window.current_plan = plan
        window._plan_valid = True
        window._populate_table(plan, reset_filters=True)
        window._update_plan_counts()
        window._update_button_states()
        self.app.processEvents()
        return plan

    def _row_for(self, plan, rel_path):
        for row, item in enumerate(plan.items):
            if item.file.rel_path == rel_path:
                self.window._ensure_plan_row(row)
                return row
        raise AssertionError(rel_path)

    def _conflict_item(self, plan):
        item = next((i for i in plan.items if i.conflict_with_existing), None)
        self.assertIsNotNone(item, "测试数据应该产生一个同名冲突")
        return item

    def _fake_dialog(self, choice):
        holder = {}

        class FakeDialog:
            def __init__(self, **kwargs):
                holder["kwargs"] = kwargs
                self.kwargs = kwargs

            def exec(self):
                return 0

            def choice(self):
                return dict(choice)

        return FakeDialog, holder

    def test_conflict_row_has_inline_entry(self):
        plan = self._load_conflict_plan()
        item = self._conflict_item(plan)
        row = self._row_for(plan, item.file.rel_path)
        cell = self.window.table.cellWidget(row, 4)
        self.assertIsNotNone(cell)
        labels = [label.text() for label in cell.findChildren(QLabel)]
        self.assertIn("将改名", labels)
        buttons = [button for button in cell.findChildren(QPushButton)
                   if button.text() == "查看两个文件"]
        self.assertEqual(len(buttons), 1)
        plain = next(i for i in plan.items if not i.conflict_with_existing)
        self.assertIsNone(
            self.window.table.cellWidget(
                self._row_for(plan, plain.file.rel_path), 4))

    def test_keep_from_row_keeps_source(self):
        plan = self._load_conflict_plan()
        item = self._conflict_item(plan)
        source_path = item.file.abs_path
        FakeDialog, holder = self._fake_dialog({
            "action": ACTION_KEEP, "filename": "x.pdf", "dir_rel": ""})
        with mock.patch.object(self.main, "ConflictDialog", FakeDialog):
            changed = self.window._open_conflict_row(item)
        self.assertTrue(changed)
        self.assertTrue(item.skipped)
        self.assertFalse(item.selected)
        self.assertTrue(os.path.exists(source_path))
        self.assertIn("留在原处", self.window.statusBar().currentMessage())
        self.assertIsNone(self.window._confirmed_revision)

    def test_unchecking_conflict_row_removes_inline_entry(self):
        """取消勾选后这行不会移动，就不能再显示「将改名 / 查看两个文件」。"""
        plan = self._load_conflict_plan()
        item = self._conflict_item(plan)
        row = self._row_for(plan, item.file.rel_path)
        self.assertIsNotNone(self.window.table.cellWidget(row, 4))
        cell = self.window.table.cellWidget(row, 0)
        box = cell.findChild(QCheckBox)
        self.assertIsNotNone(box)
        box.setChecked(False)
        self.app.processEvents()
        self.assertFalse(item.selected)
        self.assertIsNone(self.window.table.cellWidget(row, 4))
        status = self.window.table.item(row, 4)
        self.assertIsNotNone(status)
        self.assertNotEqual(status.text(), "将改名")
        box = self.window.table.cellWidget(row, 0).findChild(QCheckBox)
        box.setChecked(True)
        self.app.processEvents()
        self.assertTrue(item.selected)
        back = self.window.table.cellWidget(row, 4)
        self.assertIsNotNone(back)
        labels = [label.text() for label in back.findChildren(QLabel)]
        self.assertIn("将改名", labels)

    def test_copy_target_for_kept_row_says_stay(self):
        plan = self._load_conflict_plan()
        item = self._conflict_item(plan)
        FakeDialog, _holder = self._fake_dialog({
            "action": ACTION_KEEP, "filename": "x.pdf", "dir_rel": ""})
        with mock.patch.object(self.main, "ConflictDialog", FakeDialog):
            self.window._open_conflict_row(item)
        self.app.processEvents()
        source_path = item.file.abs_path
        row = self._row_for(plan, item.file.rel_path)
        self.window.table.selectRow(row)
        self.app.processEvents()
        copied = self.window._copy_selected_location("target")
        self.assertTrue(copied)
        self.assertEqual(QGuiApplication.clipboard().text(), source_path)
        self.assertIn("留在原处", self.window.statusBar().currentMessage())

    def test_apply_rename_from_row_only_changes_plan(self):
        plan = self._load_conflict_plan()
        item = self._conflict_item(plan)
        source_path = item.file.abs_path
        new_name = "笔记-对照后.pdf"
        FakeDialog, holder = self._fake_dialog({
            "action": ACTION_APPLY, "filename": new_name,
            "dir_rel": item.target_dir_rel})
        with mock.patch.object(self.main, "ConflictDialog", FakeDialog):
            changed = self.window._open_conflict_row(item)
        self.assertTrue(changed)
        self.assertEqual(item.target_filename, new_name)
        self.assertEqual(item.target_rel_path,
                         os.path.join(item.target_dir_rel, new_name))
        self.assertFalse(item.conflict_with_existing)
        self.assertTrue(item.is_manual_overridden)
        self.assertIn("处理同名文件", item.override_note)
        self.assertTrue(os.path.exists(source_path))
        self.assertFalse(os.path.exists(
            os.path.join(self.root, item.target_rel_path)))
        row = self._row_for(plan, item.file.rel_path)
        self.assertIsNone(self.window.table.cellWidget(row, 4))
        self.assertIn(new_name, self.window.table.item(row, 2).text())
        self.assertIn("已更新这一行", self.window.statusBar().currentMessage())

    def test_apply_change_dir_from_row(self):
        plan = self._load_conflict_plan()
        item = self._conflict_item(plan)
        other = next(i for i in plan.items
                     if i is not item and not i.conflict_with_existing)
        other.target_dir_rel = "_已整理/照片"
        other.target_filename = other.file.filename
        other.target_rel_path = os.path.join(
            "_已整理/照片", other.file.filename)
        self.window._populate_table(plan, reset_filters=True)
        self.app.processEvents()

        new_dir = "_已整理/照片"
        FakeDialog, holder = self._fake_dialog({
            "action": ACTION_APPLY, "filename": "笔记.pdf",
            "dir_rel": new_dir})
        with mock.patch.object(self.main, "ConflictDialog", FakeDialog):
            changed = self.window._open_conflict_row(item)
        self.assertTrue(changed)
        self.assertEqual(item.target_dir_rel, new_dir)
        self.assertEqual(item.target_filename, "笔记.pdf")
        self.assertEqual(item.target_rel_path,
                         os.path.join(new_dir, "笔记.pdf"))
        self.assertFalse(item.conflict_with_existing)
        self.assertIn(new_dir, holder["kwargs"]["target_dirs"])

    def test_apply_on_unselected_conflict_row_makes_it_move(self):
        """未勾选的冲突行点了「按这个处理」：这一行要真的进入这次整理。"""
        plan = self._load_conflict_plan()
        item = self._conflict_item(plan)
        item.selected = False
        self.window._populate_table(plan, reset_filters=True)
        self.window._update_plan_counts()
        self.app.processEvents()
        FakeDialog, holder = self._fake_dialog({
            "action": ACTION_APPLY, "filename": "笔记-处理.pdf",
            "dir_rel": item.target_dir_rel})
        with mock.patch.object(self.main, "ConflictDialog", FakeDialog):
            changed = self.window._open_conflict_row(item)
        self.assertTrue(changed)
        self.assertTrue(item.selected)
        self.assertFalse(item.skipped)
        self.assertFalse(item.conflict_with_existing)

    def test_cancel_and_plain_row_do_nothing(self):
        plan = self._load_conflict_plan()
        item = self._conflict_item(plan)
        before = (item.target_dir_rel, item.target_filename,
                  item.conflict_with_existing, item.selected)
        FakeDialog, holder = self._fake_dialog({
            "action": ACTION_CANCEL, "filename": "x.pdf", "dir_rel": ""})
        with mock.patch.object(self.main, "ConflictDialog", FakeDialog):
            self.assertFalse(self.window._open_conflict_row(item))
        self.assertEqual(before, (item.target_dir_rel, item.target_filename,
                                  item.conflict_with_existing, item.selected))

        plain = next(i for i in plan.items if not i.conflict_with_existing)

        def _fail(**kwargs):
            raise AssertionError("没有冲突时不应该打开对照窗口")

        with mock.patch.object(self.main, "ConflictDialog", _fail):
            self.assertFalse(self.window._open_conflict_row(plain))

    def test_inspector_conflict_button_shows_for_conflict_row(self):
        plan = self._load_conflict_plan()
        item = self._conflict_item(plan)
        self.window.table.selectRow(self._row_for(plan, item.file.rel_path))
        self.app.processEvents()
        self.window._update_inspector()
        self.assertIs(self.window._inspector_item, item)
        self.assertEqual(self.window.btn_conflict_compare.text(), "查看两个文件")
        self.assertFalse(self.window.inspector_conflict_actions.isHidden())
        plain = next(i for i in plan.items if not i.conflict_with_existing)
        self.window.table.selectRow(self._row_for(plan, plain.file.rel_path))
        self.app.processEvents()
        self.window._update_inspector()
        self.assertTrue(self.window.inspector_conflict_actions.isHidden())


if __name__ == "__main__":
    unittest.main(verbosity=2)
