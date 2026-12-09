"""优先复用已有课程文件夹。

第一层范围下，课程文件如果已有同名文件夹，不再新建同名目录：
- 唯一候选：目标直接指到已有文件夹，并注明原因
- 多个候选：默认不勾选，交给用户手动选去向
- 子文件夹里的文件、已带歧义的文件不动
"""
from __future__ import annotations

import os
import sys
import tempfile
import unittest

SRC = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if SRC not in sys.path:
    sys.path.insert(0, SRC)

from classification_config import compile_config  # noqa: E402
from planner import PlanItem, _prefer_existing_course_directories  # noqa: E402
from scanner import FileEntry, ScanResult  # noqa: E402


def entry(root: str, rel: str) -> FileEntry:
    return FileEntry(
        abs_path=os.path.join(root, rel), rel_path=rel,
        filename=os.path.basename(rel), file_type="文档",
        size=0, size_display="0 B")


def item(root: str, rel: str, **overrides) -> PlanItem:
    values = dict(
        file=entry(root, rel), course="高等数学", file_type="文档",
        rule_applied="映射：高等数学", target_dir_rel="课程/高等数学",
        target_filename=os.path.basename(rel),
        target_rel_path="课程/高等数学/" + os.path.basename(rel),
        direction="课程", semester="", category="高等数学",
        rule_key="rule:1",
    )
    values.update(overrides)
    return PlanItem(**values)


class PreferExistingDirTests(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp(prefix="prefer_existing_")
        self.compiled = compile_config()
        self.result = ScanResult(root=self.root)

    def mkdir(self, rel: str) -> str:
        path = os.path.join(self.root, rel)
        os.makedirs(path, exist_ok=True)
        return path

    def test_unique_existing_folder_is_reused(self):
        self.mkdir("高等数学")
        target = item(self.root, "作业.pdf")
        _prefer_existing_course_directories([target], self.result, self.compiled)
        self.assertEqual(target.target_dir_rel, "高等数学")
        self.assertIn("优先使用现有课程文件夹", target.rule_applied)

    def test_multiple_candidates_stay_unchecked(self):
        from types import SimpleNamespace
        self.mkdir("高等数学")
        self.mkdir(os.path.join("学期A", "高等数学"))
        # 让「学期A」按学期文件夹处理，于是同一门课有两个现有目录
        self.compiled.semester_by_source["学期a"] = SimpleNamespace(
            semester="2026秋-大二上")
        target = item(self.root, "作业.pdf")
        _prefer_existing_course_directories([target], self.result, self.compiled)
        self.assertFalse(target.selected)
        self.assertIn("多个同名现有目录", target.rule_applied)
        self.assertEqual(target.target_dir_rel, "课程/高等数学")

    def test_nested_file_is_left_alone(self):
        self.mkdir("高等数学")
        nested = item(self.root, os.path.join("子文件夹", "作业.pdf"))
        _prefer_existing_course_directories([nested], self.result, self.compiled)
        self.assertEqual(nested.target_dir_rel, "课程/高等数学")

    def test_ambiguous_item_is_left_alone(self):
        self.mkdir("高等数学")
        ambiguous = item(self.root, "作业.pdf",
                         ambiguity={"candidates": [], "reason": "同名"})
        _prefer_existing_course_directories([ambiguous], self.result, self.compiled)
        self.assertEqual(ambiguous.target_dir_rel, "课程/高等数学")


if __name__ == "__main__":
    unittest.main()
