"""第一批「文件名和位置」的测试。

覆盖：默认只显示文件名、同名补最短可区分父目录、悬停完整路径（可换行）、
键盘/详情栏复制位置、留在原处的行只说明原处。
"""

from __future__ import annotations

import os
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtGui import QGuiApplication  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from preview_names import shortest_unique_names, wrap_path_for_tip  # noqa: E402

try:
    from ._paths import rel as norm_path
except ImportError:  # 直接执行本文件时没有包上下文
    from _paths import rel as norm_path


class ShortestNameTests(unittest.TestCase):
    def test_unique_basename_stays_plain(self):
        names = shortest_unique_names(["课程/高数/笔记.pdf", "随手记.txt"])
        self.assertEqual(names["课程/高数/笔记.pdf"], "笔记.pdf")
        self.assertEqual(names["随手记.txt"], "随手记.txt")

    def test_duplicate_basenames_get_shortest_parent(self):
        names = shortest_unique_names([
            "课程资料/高数/笔记.pdf",
            "项目/笔记.pdf",
            "随手记.txt",
        ])
        self.assertEqual(names["项目/笔记.pdf"], "项目/笔记.pdf")
        self.assertEqual(names["课程资料/高数/笔记.pdf"], "高数/笔记.pdf")
        self.assertEqual(names["随手记.txt"], "随手记.txt")

    def test_three_levels_pick_shortest_distinguishing_depth(self):
        names = shortest_unique_names([
            "a/2025/高数/笔记.pdf",
            "b/2025/高数/笔记.pdf",
            "c/2024/线代/笔记.pdf",
        ])
        # a 与 b 在「2025/高数」这一层就能分开，c 只补「线代」。
        self.assertEqual(names["a/2025/高数/笔记.pdf"], "a/2025/高数/笔记.pdf")
        self.assertEqual(names["b/2025/高数/笔记.pdf"], "b/2025/高数/笔记.pdf")
        self.assertEqual(names["c/2024/线代/笔记.pdf"], "线代/笔记.pdf")

    def test_wrap_path_keeps_every_character(self):
        path = "/Users/someone/资料库/课程资料/高等数学/第一章/极限/笔记文件.pdf"
        wrapped = wrap_path_for_tip(path, width=18)
        self.assertIn("\n", wrapped)
        self.assertEqual(wrapped.replace("\n", ""), path)


class _WindowFixture(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        import main
        self.main = main
        self.root = tempfile.mkdtemp(prefix="archivebox_names_")
        for rel, text in (
                ("课程资料/高数/笔记.pdf", "极限 导数"),
                ("项目/笔记.pdf", "项目笔记"),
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

    def _load_plan(self):
        from scanner import scan_directory
        from planner import generate_plan
        window = self.window
        window.path_edit.setText(self.root)
        window.btn_scan.setEnabled(True)
        self.assertTrue(window._reset_for_new_dir(self.root))
        result = scan_directory(self.root)
        plan = generate_plan(result, window.mode, window.rules)
        window.scan_result = result
        window.current_plan = plan
        window._plan_valid = True
        window._populate_table(plan, reset_filters=True)
        window._update_plan_counts()
        window._update_button_states()
        self.app.processEvents()
        return plan

    @staticmethod
    def _find_row(window, plan, rel_path):
        want = norm_path(rel_path)
        for row, item in enumerate(plan.items):
            if norm_path(item.file.rel_path) == want:
                window._ensure_plan_row(row)
                return row
        raise AssertionError(f"计划里没有 {rel_path}")


class PreviewLocationTests(_WindowFixture):
    def test_headers_say_where_now_and_after(self):
        headers = [self.window.table.horizontalHeaderItem(i).text()
                   for i in range(6)]
        self.assertEqual(headers[1], "现在的位置")
        self.assertEqual(headers[2], "整理后的位置")

    def test_same_names_show_short_parent_folder(self):
        plan = self._load_plan()
        source_texts = {}
        for item in plan.items:
            row = self._find_row(self.window, plan, item.file.rel_path)
            source_texts[norm_path(item.file.rel_path)] = self.window.table.item(row, 1).text()
        self.assertEqual(source_texts["课程资料/高数/笔记.pdf"], "高数/笔记.pdf")
        self.assertEqual(source_texts["项目/笔记.pdf"], "项目/笔记.pdf")
        self.assertEqual(source_texts["随手记.txt"], "随手记.txt")
        # 表格里不再直接写长相对路径。
        self.assertNotIn("/", source_texts["随手记.txt"])

    def test_target_column_uses_short_name(self):
        plan = self._load_plan()
        for item in plan.items:
            row = self._find_row(self.window, plan, item.file.rel_path)
            shown = self.window.table.item(row, 2).text()
            self.assertTrue(shown)
            self.assertNotIn(os.sep + os.sep, shown)
            self.assertLess(shown.count(os.sep), 2)

    def test_skipped_row_says_stays_here(self):
        from planner import skip_plan_item
        plan = self._load_plan()
        rel = "随手记.txt"
        self.assertIsNotNone(skip_plan_item(plan, rel))
        self.window._populate_table(plan, reset_filters=False)
        row = self._find_row(self.window, plan, rel)
        self.assertEqual(self.window.table.item(row, 2).text(), "留在原处")

    def test_hover_text_has_full_paths(self):
        plan = self._load_plan()
        item = plan.items[0]
        current = self.window._hover_path_text(item, 1)
        target = self.window._hover_path_text(item, 2)
        self.assertIn("现在的位置", current)
        self.assertIn(norm_path(item.file.abs_path), norm_path(current.replace("\n", "")))
        self.assertIn("整理后的位置", target)
        self.assertIn(norm_path(self.root), norm_path(target.replace("\n", "")))

    def test_cancel_hover_clears_pending_tip(self):
        plan = self._load_plan()
        self.window._hover_tip_key = (0, 1, "x")
        self.window._cancel_hover_path_tip()
        self.assertIsNone(self.window._hover_tip_key)

    def test_keyboard_copy_copies_current_and_target(self):
        plan = self._load_plan()
        row = self._find_row(self.window, plan, "随手记.txt")
        self.window.table.selectRow(row)
        self.app.processEvents()
        self.assertTrue(self.window._copy_selected_location("current"))
        self.assertEqual(
            QGuiApplication.clipboard().text(),
            plan.items[row].file.abs_path)
        self.assertTrue(self.window._copy_selected_location("target"))
        self.assertEqual(
            QGuiApplication.clipboard().text(),
            self.window._abs_target_path(plan.items[row]))

    def test_inspector_shows_and_copies_locations(self):
        plan = self._load_plan()
        row = self._find_row(self.window, plan, "随手记.txt")
        self.window.table.selectRow(row)
        self.window._update_inspector()
        self.app.processEvents()
        current_shown = self.window.inspector_current.text().replace("\u200b", "")
        target_shown = self.window.inspector_target.text().replace("\u200b", "")
        self.assertIn(self.root, current_shown)
        self.assertIn(self.main.TARGET_ROOT, target_shown)
        self.assertTrue(self.window.btn_copy_current.isEnabled())
        self.assertTrue(self.window.btn_copy_target.isEnabled())
        self.window._copy_inspector_location("current")
        self.assertEqual(QGuiApplication.clipboard().text(),
                         plan.items[row].file.abs_path)


if __name__ == "__main__":
    unittest.main(verbosity=2)
