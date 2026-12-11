"""第二批第一切片：双根（整理到已有文件夹）的执行与撤销测试。"""

from __future__ import annotations

import os
import shutil
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import planner
import scanner
from executor import execute_plan, undo_latest_batch
from planner import (
    DEFAULT_COURSE_RULES, MODE_BY_COURSE_THEN_TYPE, build_plan,
    plan_target_base, retarget_plan,
)
from storage import Storage


class DoubleRootExecuteTests(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp(prefix="ab_dre_")
        self.source = os.path.join(self.root, "来源")
        self.target = os.path.join(self.root, "目标库")
        os.makedirs(self.source)
        os.makedirs(self.target)
        for name, body in (("笔记.pdf", "笔记内容"), ("作业.pdf", "作业内容")):
            with open(os.path.join(self.source, name), "w",
                      encoding="utf-8") as f:
                f.write(body)
        self.scan = scanner.scan_directory(self.source)
        self.storage = Storage(self.source)

    def tearDown(self):
        try:
            self.storage.close()
        except Exception:
            pass
        shutil.rmtree(self.root, ignore_errors=True)

    def _double_plan(self):
        plan = build_plan(
            self.scan, MODE_BY_COURSE_THEN_TYPE, DEFAULT_COURSE_RULES,
            compute_duplicates=False)
        retarget_plan(plan, self.target)
        self.assertGreaterEqual(plan.selected_count, 2)
        return plan

    def test_execute_moves_into_other_folder_and_records_target_root(self):
        plan = self._double_plan()
        selected = [i for i in plan.items if i.selected]
        result = execute_plan(plan, self.storage)
        self.assertEqual(result.errors, [])
        self.assertEqual(result.moved, len(selected))
        for item in selected:
            moved_path = os.path.join(self.target, item.target_rel_path)
            self.assertTrue(os.path.isfile(moved_path), moved_path)
            self.assertFalse(
                os.path.exists(os.path.join(self.source, item.file.rel_path)))
        batch = self.storage.get_batch(result.batch_id)
        self.assertEqual(os.path.normcase(batch.target_root),
                         os.path.normcase(os.path.abspath(self.target)))
        for action in batch.actions:
            self.assertFalse(action.target_rel.startswith(planner.TARGET_ROOT))
        # 目标根下每一条记录路径都能解析到真实文件。
        for action in batch.actions:
            self.assertTrue(os.path.isfile(
                os.path.join(self.target, action.target_rel)))

    def test_undo_puts_files_back_and_cleans_target_dirs(self):
        plan = self._double_plan()
        selected = [i for i in plan.items if i.selected]
        result = execute_plan(plan, self.storage)
        self.assertEqual(result.moved, len(selected))
        undo = undo_latest_batch(self.storage)
        self.assertEqual(undo.errors_list, [])
        self.assertEqual(undo.restored, len(selected))
        for item in selected:
            self.assertTrue(os.path.isfile(
                os.path.join(self.source, item.file.rel_path)))
        # 目标根保留，但这次新建的空目录被清掉。
        self.assertTrue(os.path.isdir(self.target))
        leftovers = [name for name in os.listdir(self.target)
                     if not name.startswith(".")]
        self.assertEqual(leftovers, [])

    def test_target_file_appearing_after_plan_is_not_overwritten(self):
        plan = self._double_plan()
        victim = next(i for i in plan.items if i.selected)
        occupied = os.path.join(self.target, victim.target_rel_path)
        os.makedirs(os.path.dirname(occupied), exist_ok=True)
        with open(occupied, "w", encoding="utf-8") as f:
            f.write("目标库后来出现的文件")
        result = execute_plan(plan, self.storage)
        self.assertEqual(result.moved, plan.selected_count - 1)
        with open(occupied, encoding="utf-8") as f:
            self.assertEqual(f.read(), "目标库后来出现的文件")
        self.assertTrue(os.path.isfile(
            os.path.join(self.source, victim.file.rel_path)))

    def test_bad_target_aborts_before_any_file_moves(self):
        plan = self._double_plan()
        shutil.rmtree(self.target)
        result = execute_plan(plan, self.storage)
        self.assertEqual(result.batch_id, 0)
        self.assertTrue(any("已停止整理" in e for e in result.errors))
        self.assertTrue(os.path.isfile(os.path.join(self.source, "笔记.pdf")))

    def test_old_single_root_batch_uses_display_root(self):
        batch = self.storage.get_batch(0)
        self.assertIsNone(batch)
        plan = build_plan(
            self.scan, MODE_BY_COURSE_THEN_TYPE, DEFAULT_COURSE_RULES,
            compute_duplicates=False)
        result = execute_plan(plan, self.storage)
        batch = self.storage.get_batch(result.batch_id)
        self.assertEqual(batch.target_root, "")
        self.assertEqual(os.path.normcase(self.storage.batch_target_base(batch)),
                         os.path.normcase(os.path.abspath(self.source)))
        self.assertEqual(os.path.normcase(plan_target_base(plan)),
                         os.path.normcase(os.path.abspath(self.source)))


if __name__ == "__main__":
    unittest.main(verbosity=2)
