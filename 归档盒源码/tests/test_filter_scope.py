"""第一批细节③：筛选后提前标出完整操作范围。

要求：筛选后提前标出完整操作范围（例「本次将移动 12 个，当前显示其中 4 个」
＋「查看这 12 个」）；复用隐藏勾选统计；筛选与勾选独立；
确认前能复核全部合法项目与实际总数。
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

from PySide6.QtWidgets import QApplication  # noqa: E402


class FilterScopeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        import main
        self.main = main
        self.root = tempfile.mkdtemp(prefix="archivebox_scope_")
        self.names = [f"报告{index:02d}.txt" for index in range(1, 13)]
        for index, name in enumerate(self.names):
            with open(os.path.join(self.root, name), "w",
                      encoding="utf-8") as handle:
                handle.write(f"报告内容 {index}")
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

    def _scope_text(self):
        return self.window.scope_hint_label.text()

    def test_scope_hint_after_search_filter(self):
        plan = self._load_plan()
        self.assertEqual(plan.selected_count, 12)
        self.assertTrue(self.window.scope_hint_row.isHidden())

        self.window.plan_search.setText("01")
        self.app.processEvents()
        self.assertFalse(self.window.scope_hint_row.isHidden())
        self.assertIn("本次将移动 12 个文件", self._scope_text())
        self.assertIn("当前显示其中 1 个", self._scope_text())
        self.assertEqual(self.window.btn_show_selected.text(), "查看这 12 个")
        self.assertIn("可见 1 项", self.window.plan_counts_label.text())
        # 筛选与勾选独立：筛选本身不改任何勾选。
        self.assertEqual(plan.selected_count, 12)
        self.assertTrue(all(item.selected for item in plan.items))
        # 「开始整理」仍然代表全部 12 个。
        self.assertEqual(self.window.btn_execute.text(), "整理这 12 个文件")

        self.window.plan_search.setText("0")
        self.app.processEvents()
        self.assertIn("当前显示其中 10 个", self._scope_text())

        self.window.plan_search.clear()
        self.app.processEvents()
        self.assertTrue(self.window.scope_hint_row.isHidden())

    def test_reveal_all_selected_clears_filters(self):
        plan = self._load_plan()
        self.window.plan_search.setText("1")
        self.window.pending_check.setChecked(True)
        self.app.processEvents()
        self.assertFalse(self.window.scope_hint_row.isHidden())

        self.window.btn_show_selected.click()
        self.app.processEvents()

        self.assertEqual(self.window.plan_search.text(), "")
        self.assertFalse(self.window.pending_check.isChecked())
        self.assertFalse(self.window.conflict_check.isChecked())
        self.assertEqual(self.window.type_filter.currentIndex(), 0)
        self.assertEqual(self.window.dir_filter.currentIndex(), 0)
        self.assertTrue(self.window.scope_hint_row.isHidden())
        for row in range(self.window.table.rowCount()):
            self.assertFalse(self.window.table.isRowHidden(row))
        self.assertEqual(plan.selected_count, 12)
        self.assertIn("已显示本次会移动的全部 12 个文件",
                      self.window.statusBar().currentMessage())

    def test_collapsed_group_counts_as_hidden_scope(self):
        plan = self._load_plan()
        self.assertTrue(self.window._group_order)
        self.window._group_buttons[self.window._group_order[0]].click()
        self.app.processEvents()
        self.assertFalse(self.window.scope_hint_row.isHidden())
        self.assertIn("本次将移动 12 个文件", self._scope_text())
        self.assertNotIn("当前显示其中 12 个", self._scope_text())

        self.window.btn_show_selected.click()
        self.app.processEvents()
        self.assertEqual(self.window._collapsed_groups, set())
        self.assertTrue(self.window.scope_hint_row.isHidden())
        for row in range(self.window.table.rowCount()):
            self.assertFalse(self.window.table.isRowHidden(row))

    def test_confirm_dialog_still_knows_full_total(self):
        plan = self._load_plan()
        self.window.plan_search.setText("01")
        self.app.processEvents()
        hidden_selected = sum(
            1 for i, flag in enumerate(self.window._visible_flags)
            if not flag and plan.items[i].selected)
        self.assertEqual(hidden_selected, 11)
        dialog = self.main.ExecuteConfirmDialog(
            plan.root, plan, hidden_selected=hidden_selected)
        texts = [label.text() for label in dialog.findChildren(self.main.QLabel)]
        joined = "\n".join(texts)
        self.assertIn("会移动：", joined)
        self.assertIn("12 个文件", joined)
        self.assertIn("当前筛选或折叠隐藏了 11 个", joined)
        dialog.deleteLater()


if __name__ == "__main__":
    unittest.main(verbosity=2)
