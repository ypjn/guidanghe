"""整理范围指纹：执行前重扫必须能发现预览之后的范围变化。

复现（Windows 原生验收）：预览 12 个文件后新增 1 个文件，旧预览仍能执行。
这里只使用临时样例目录。
"""

from __future__ import annotations

import os
import shutil
import sys
import tempfile
import unittest

SRC = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, SRC)

import scanner  # noqa: E402


def _write(path: str, text: str) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(text)


class ScopeFingerprintTest(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp(prefix="scope_fp_")
        _write(os.path.join(self.root, "2026秋 高等数学 作业 1.txt"), "a")
        _write(os.path.join(self.root, "资料 夹", "讲义 2.txt"), "bb")

    def tearDown(self):
        shutil.rmtree(self.root, ignore_errors=True)

    def _fp(self):
        return scanner.rescan_fingerprint(self.root)

    def test_same_tree_gives_same_fingerprint(self):
        first = self._fp()
        self.assertEqual(first, self._fp())
        self.assertEqual(
            first,
            scanner.scope_fingerprint(scanner.scan_directory(self.root)))

    def test_added_file_changes_fingerprint(self):
        before = self._fp()
        _write(os.path.join(self.root, "2026秋 高等数学 作业 4.txt"), "new")
        self.assertNotEqual(before, self._fp())

    def test_deleted_file_changes_fingerprint(self):
        before = self._fp()
        os.remove(os.path.join(self.root, "2026秋 高等数学 作业 1.txt"))
        self.assertNotEqual(before, self._fp())

    def test_size_change_changes_fingerprint(self):
        before = self._fp()
        _write(os.path.join(self.root, "2026秋 高等数学 作业 1.txt"), "aaaa")
        self.assertNotEqual(before, self._fp())

    def test_app_internal_directory_is_not_scope(self):
        before = self._fp()
        _write(os.path.join(self.root, ".organizer", "history.db"), "x")
        self.assertEqual(before, self._fp())

    def test_intake_scope_uses_only_selected_paths(self):
        selected = os.path.join(self.root, "2026秋 高等数学 作业 1.txt")
        before = scanner.rescan_fingerprint(self.root, only_paths=[selected])
        _write(os.path.join(self.root, "其他 新文件.txt"), "new")
        self.assertEqual(
            before,
            scanner.rescan_fingerprint(self.root, only_paths=[selected]))
        os.remove(selected)
        self.assertNotEqual(
            before,
            scanner.rescan_fingerprint(self.root, only_paths=[selected]))


if __name__ == "__main__":
    unittest.main()
