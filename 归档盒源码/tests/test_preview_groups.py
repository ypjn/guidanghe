"""第一批细节①：预览按最终去向折叠分组。

要求：以最终预计目录分组（例「课程资料 · 8 个」「照片 · 4 个」
「留在原处 · 3 个」）；点击组查看/折叠文件；展开折叠不改变任何勾选；
跨来源同名项仍能指出正确文件。
"""

from __future__ import annotations

import os
import sys
import tempfile
import unittest
from types import SimpleNamespace

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication  # noqa: E402

from preview_groups import (  # noqa: E402
    STAY_GROUP_KEY, STAY_GROUP_LABEL, build_groups, format_group_label,
    group_key_for_item,
)

try:
    from ._paths import rel as norm_path
except ImportError:  # 直接执行本文件时没有包上下文
    from _paths import rel as norm_path


def _item(target, selected=True, skipped=False, kind="file"):
    return SimpleNamespace(target_rel_path=target, selected=selected,
                           skipped=skipped, action_kind=kind)


class GroupLogicTests(unittest.TestCase):
    def test_groups_follow_final_target_folder(self):
        plan = SimpleNamespace(items=[
            _item("_已整理/课程资料/高数/a.pdf"),
            _item("_已整理/课程资料/高数/b.pdf"),
            _item("_已整理/照片/假期.jpg"),
        ])
        groups = build_groups(plan)
        self.assertEqual([g.label for g in groups], ["课程资料", "照片"])
        self.assertEqual([g.count for g in groups], [2, 1])
        self.assertEqual(groups[0].format_label(), "课程资料 · 2 个")

    def test_stays_here_group_last(self):
        plan = SimpleNamespace(items=[
            _item("_已整理/课程资料/a.pdf"),
            _item("_已整理/课程资料/b.pdf", kind="keep"),
            _item("_已整理/照片/c.jpg", skipped=True),
            _item("_已整理/照片/d.jpg", selected=False),
        ])
        groups = build_groups(plan)
        self.assertEqual(groups[-1].key, STAY_GROUP_KEY)
        self.assertEqual(groups[-1].label, STAY_GROUP_LABEL)
        self.assertEqual(groups[-1].count, 3)

    def test_selected_without_target_stays(self):
        key, label = group_key_for_item(_item("", selected=True))
        self.assertEqual(key, STAY_GROUP_KEY)
        self.assertEqual(format_group_label(label, 1), "留在原处 · 1 个")

    def test_target_root_and_backslashes_are_normalized(self):
        key, label = group_key_for_item(
            _item("_已整理\\照片\\假期.jpg"))
        self.assertEqual(key, "dir:照片")
        self.assertEqual(label, "照片")


class _WindowFixture(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        import main
        self.main = main
        self.root = tempfile.mkdtemp(prefix="archivebox_groups_")
        for rel, text in (
                ("课程资料/高数/笔记.pdf", "高数笔记"),
                ("项目/笔记.pdf", "项目笔记"),
                ("照片/假期.jpg", "照片"),
                ("随手记.txt", "随手记")):
            path = os.path.join(self.root, rel)
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, "w", encoding="utf-8") as handle:
                handle.write(text)
        self.window = main.MainWindow()
        self.window.resize(1280, 800)
        self.window.show()
        self.app.processEvents()

    def tearDown(self):
        self.window.close()
        self.window.deleteLater()
        self.app.processEvents()

    def _load_grouped_plan(self):
        from scanner import scan_directory
        from planner import generate_plan, skip_plan_item
        window = self.window
        window.path_edit.setText(self.root)
        window.btn_scan.setEnabled(True)
        self.assertTrue(window._reset_for_new_dir(self.root))
        result = scan_directory(self.root)
        plan = generate_plan(result, window.mode, window.rules)
        targets = {
            "课程资料/高数/笔记.pdf": "_已整理/课程资料/高数/笔记.pdf",
            "项目/笔记.pdf": "_已整理/课程资料/项目/笔记.pdf",
            "照片/假期.jpg": "_已整理/照片/假期.jpg",
        }
        for item in plan.items:
            key = norm_path(item.file.rel_path)
            if key in targets:
                item.selected = True
                item.target_rel_path = targets[key]
        self.assertIsNotNone(skip_plan_item(plan, "随手记.txt"))
        window.scan_result = result
        window.current_plan = plan
        window._plan_valid = True
        window._populate_table(plan, reset_filters=True)
        window._update_plan_counts()
        window._update_button_states()
        self.app.processEvents()
        return plan

    def _row_for(self, plan, rel_path):
        want = norm_path(rel_path)
        for row, item in enumerate(plan.items):
            if norm_path(item.file.rel_path) == want:
                self.window._ensure_plan_row(row)
                return row
        raise AssertionError(rel_path)

    def test_group_bar_lists_counts_by_target(self):
        self._load_grouped_plan()
        texts = [self.window._group_buttons[key].text()
                 for key in self.window._group_order]
        self.assertEqual(texts[-1], "留在原处 · 1 个")
        self.assertEqual(sorted(texts[:-1]), ["照片 · 1 个", "课程资料 · 2 个"])
        self.assertTrue(self.window.group_host.isVisible())

    def test_collapse_and_expand_keep_every_selection(self):
        plan = self._load_grouped_plan()
        before = {item.file.rel_path: item.selected for item in plan.items}
        before_checked = {}
        for item in plan.items:
            row = self._row_for(plan, item.file.rel_path)
            cell = self.window.table.cellWidget(row, 0)
            box = cell.findChild(self.main.QCheckBox) if cell else None
            before_checked[item.file.rel_path] = bool(box and box.isChecked())
        self.window._group_buttons["dir:课程资料"].click()
        self.app.processEvents()
        self.assertIn("dir:课程资料", self.window._collapsed_groups)
        for item in plan.items:
            row = self._row_for(plan, item.file.rel_path)
            hidden = self.window.table.isRowHidden(row)
            if norm_path(item.file.rel_path) in ("课程资料/高数/笔记.pdf",
                                                 "项目/笔记.pdf"):
                self.assertTrue(hidden)
            else:
                self.assertFalse(hidden)
        self.assertEqual(before, {item.file.rel_path: item.selected
                                  for item in plan.items})
        for item in plan.items:
            row = self._row_for(plan, item.file.rel_path)
            cell = self.window.table.cellWidget(row, 0)
            box = cell.findChild(self.main.QCheckBox) if cell else None
            self.assertEqual(before_checked[item.file.rel_path],
                             bool(box and box.isChecked()))
        self.assertIn("可见 2 项", self.window.plan_counts_label.text())
        self.window._group_buttons["dir:课程资料"].click()
        self.app.processEvents()
        self.assertFalse(self.window.table.isRowHidden(
            self._row_for(plan, "课程资料/高数/笔记.pdf")))

    def test_collapse_all_and_expand_all(self):
        plan = self._load_grouped_plan()
        self.window.btn_groups_collapse.click()
        self.app.processEvents()
        for item in plan.items:
            self.assertTrue(self.window.table.isRowHidden(
                self._row_for(plan, item.file.rel_path)))
        self.assertIn("可见 0 项", self.window.plan_counts_label.text())
        self.window.btn_groups_expand.click()
        self.app.processEvents()
        for item in plan.items:
            self.assertFalse(self.window.table.isRowHidden(
                self._row_for(plan, item.file.rel_path)))

    def test_same_basename_cross_source_stays_identifiable(self):
        plan = self._load_grouped_plan()
        left = self.window.table.item(
            self._row_for(plan, "课程资料/高数/笔记.pdf"), 1).text()
        right = self.window.table.item(
            self._row_for(plan, "项目/笔记.pdf"), 1).text()
        self.assertNotEqual(left, right)
        self.assertIn("高数", left)
        self.assertIn("项目", right)
        # 折叠不会把两个同名项混成一条。
        self.window._group_buttons["dir:课程资料"].click()
        self.app.processEvents()
        self.window._group_buttons["dir:课程资料"].click()
        self.app.processEvents()
        self.assertEqual(left, self.window.table.item(
            self._row_for(plan, "课程资料/高数/笔记.pdf"), 1).text())


if __name__ == "__main__":
    unittest.main(verbosity=2)
