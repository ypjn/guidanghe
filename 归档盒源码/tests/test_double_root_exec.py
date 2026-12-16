"""第二批第一切片：双根（整理到已有文件夹）的执行与撤销测试。"""

from __future__ import annotations

import hashlib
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

    def test_undo_puts_files_back_and_keeps_empty_target_dirs(self):
        plan = self._double_plan()
        selected = [i for i in plan.items if i.selected]
        paths = [(os.path.join(self.source, item.file.rel_path),
                  os.path.join(self.target, item.target_rel_path))
                 for item in selected]
        def digest(path):
            with open(path, "rb") as f:
                return hashlib.sha256(f.read()).hexdigest()

        before = [digest(src) for src, _ in paths]
        result = execute_plan(plan, self.storage)
        self.assertEqual(result.moved, len(selected), result.errors)
        folders = {}
        for (src, dest), sha in zip(paths, before):
            self.assertFalse(os.path.lexists(src))
            self.assertEqual(digest(dest), sha)
            parent = os.path.dirname(dest)
            while parent != self.target:
                folders[parent] = os.lstat(parent)
                parent = os.path.dirname(parent)

        undo = undo_latest_batch(self.storage)
        self.assertEqual(undo.errors_list, [])
        self.assertEqual(undo.restored, len(selected))
        self.assertTrue(undo.is_complete)
        self.assertEqual(self.storage.get_batch(result.batch_id).status, "undone")
        for (src, dest), sha in zip(paths, before):
            self.assertEqual(digest(src), sha)
            self.assertFalse(os.path.lexists(dest))
        self.assertTrue(folders)
        observed = set()
        for root, children, files in os.walk(self.target):
            self.assertEqual(files, [], root)
            for name in children:
                path = os.path.join(root, name)
                self.assertFalse(os.path.islink(path), path)
                self.assertTrue(os.path.samestat(os.lstat(path), folders[path]), path)
                observed.add(path)
        self.assertEqual(observed, folders.keys())
        self.assertIn("所以先保留", "\n".join(undo.notes))

    def test_undo_keeps_preexisting_empty_parent_in_target(self):
        """目标里原来就有的空父目录，撤销后必须还在。

        这次新建的空目录先保留，里面不能再有文件。只看「文件回到了原处」不够：
        整理必须真实发生过，撤销后再按哈希核对。
        """
        plan = self._double_plan()
        selected = [item for item in plan.items if item.selected]
        self.assertGreaterEqual(len(selected), 1)
        before = {}
        tops = set()
        for item in selected:
            parts = item.target_rel_path.split(os.sep)
            self.assertGreaterEqual(
                len(parts), 3, item.target_rel_path)
            top = parts[0]
            os.makedirs(os.path.join(self.target, top), exist_ok=True)
            tops.add(top)
            src = os.path.join(self.source, item.file.rel_path)
            with open(src, "rb") as handle:
                before[item.file.rel_path] = hashlib.sha256(handle.read()).hexdigest()

        result = execute_plan(plan, self.storage)
        self.assertEqual(result.moved, len(selected), result.errors)
        for item in selected:
            src = os.path.join(self.source, item.file.rel_path)
            dst = os.path.join(self.target, item.target_rel_path)
            self.assertFalse(os.path.exists(src))
            with open(dst, "rb") as handle:
                self.assertEqual(
                    hashlib.sha256(handle.read()).hexdigest(),
                    before[item.file.rel_path])

        undo = undo_latest_batch(self.storage)
        self.assertEqual(undo.restored, len(selected), undo.errors_list)
        self.assertEqual(undo.errors, 0, undo.errors_list)
        for item in selected:
            src = os.path.join(self.source, item.file.rel_path)
            dst = os.path.join(self.target, item.target_rel_path)
            self.assertFalse(os.path.exists(dst))
            with open(src, "rb") as handle:
                self.assertEqual(
                    hashlib.sha256(handle.read()).hexdigest(),
                    before[item.file.rel_path])
        for top in tops:
            kept = os.path.join(self.target, top)
            self.assertTrue(
                os.path.isdir(kept),
                f"撤销被记成恢复 {undo.restored} 项，"
                f"但目标里原来就有的空文件夹不见了：{top}")
            for dirpath, dirnames, filenames in os.walk(kept):
                self.assertEqual(filenames, [], dirpath)
                for name in dirnames:
                    self.assertFalse(os.path.islink(os.path.join(dirpath, name)))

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
