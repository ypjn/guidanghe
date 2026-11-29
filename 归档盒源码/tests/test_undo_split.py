"""按文件撤销只放回勾选的文件；按批次撤销仍一次恢复整批。"""
from __future__ import annotations

import os
import shutil
import sys
import tempfile
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

SRC = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if SRC not in sys.path:
    sys.path.insert(0, SRC)

from classification_config import default_config  # noqa: E402
from executor import execute_plan, undo_latest_batch, undo_selected_actions  # noqa: E402
from planner import MODE_BY_DIRECTION_SEMESTER, build_plan  # noqa: E402
from scanner import scan_directory  # noqa: E402
from storage import Storage  # noqa: E402


class UndoSplitTests(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp(prefix="archivebox_undo_split_")
        self._write("甲.txt", "第一份笔记" * 8)
        self._write("乙.txt", "第二份笔记" * 8)

    def tearDown(self):
        shutil.rmtree(self.root, ignore_errors=True)

    def _write(self, name, text):
        path = os.path.join(self.root, name)
        with open(path, "w", encoding="utf-8") as handle:
            handle.write(text)
        return path

    def _moved_actions(self, storage):
        batch = storage.get_undoable_batch()
        self.assertIsNotNone(batch)
        actions = [
            action for action in storage.get_actions(batch.batch_id)
            if action.status == "moved"
        ]
        self.assertGreaterEqual(len(actions), 2)
        return batch, actions

    def test_file_undo_leaves_the_other_file_in_place(self):
        scan = scan_directory(self.root, detect_project_roots=False)
        plan = build_plan(
            scan, MODE_BY_DIRECTION_SEMESTER, [], config=default_config(),
            compute_duplicates=False)
        for item in plan.items:
            item.selected = True
        storage = Storage(self.root)
        try:
            done = execute_plan(plan, storage)
            self.assertGreaterEqual(done.moved, 2)
            batch, actions = self._moved_actions(storage)
            first, second = actions[0], actions[1]
            result = undo_selected_actions(storage, [first.action_index])
            self.assertTrue(result.by_file)
            self.assertEqual(result.restored, 1)
            self.assertEqual(result.conflict, 0)
            self.assertTrue(os.path.isfile(os.path.join(self.root, first.source_rel)))
            self.assertFalse(os.path.isfile(os.path.join(self.root, first.target_rel)))
            self.assertFalse(os.path.isfile(os.path.join(self.root, second.source_rel)))
            self.assertTrue(os.path.isfile(os.path.join(self.root, second.target_rel)))
            refreshed = storage.get_batch(batch.batch_id)
            self.assertEqual(refreshed.status, "partial_undone")
            rest = undo_latest_batch(storage)
            self.assertFalse(rest.by_file)
            self.assertEqual(rest.restored, 1)
            self.assertTrue(os.path.isfile(os.path.join(self.root, second.source_rel)))
            self.assertEqual(storage.get_batch(batch.batch_id).status, "undone")
        finally:
            storage.close()

    def test_empty_file_selection_does_not_undo_the_batch(self):
        scan = scan_directory(self.root, detect_project_roots=False)
        plan = build_plan(
            scan, MODE_BY_DIRECTION_SEMESTER, [], config=default_config(),
            compute_duplicates=False)
        for item in plan.items:
            item.selected = True
        storage = Storage(self.root)
        try:
            execute_plan(plan, storage)
            batch, actions = self._moved_actions(storage)
            result = undo_selected_actions(storage, [])
            self.assertEqual(result.restored, 0)
            self.assertTrue(result.errors_list)
            self.assertEqual(storage.get_batch(batch.batch_id).status, "done")
            self.assertTrue(os.path.isfile(
                os.path.join(self.root, actions[0].target_rel)))
        finally:
            storage.close()


if __name__ == "__main__":
    unittest.main()
