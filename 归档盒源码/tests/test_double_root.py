"""第二批第一切片：双根（整理到已有文件夹）校验与计划改造的测试。"""

from __future__ import annotations

import os
import shutil
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import planner
import scanner
from planner import (
    DEFAULT_COURSE_RULES, MODE_BY_COURSE_THEN_TYPE, TARGET_ROOT,
    build_plan, plan_target_base, retarget_plan,
)
from double_root import (
    _is_link_like, is_within, same_volume, validate_destination,
)


class _FakeStat:
    def __init__(self, device):
        self.st_dev = device


class DestinationValidationTests(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp(prefix="ab_dr_")
        self.source = os.path.join(self.root, "来源")
        self.target = os.path.join(self.root, "目标库")
        os.makedirs(self.source)
        os.makedirs(self.target)

    def tearDown(self):
        shutil.rmtree(self.root, ignore_errors=True)

    def test_accepts_two_separate_folders_for_same_volume(self):
        self.assertEqual(validate_destination(self.source, self.target), "")

    def test_rejects_same_folder(self):
        self.assertIn("同一个", validate_destination(self.source, self.source))

    def test_rejects_target_inside_source(self):
        inside = os.path.join(self.source, "子目录")
        os.makedirs(inside)
        self.assertIn("目标文件夹在来源文件夹里面", validate_destination(
            self.source, inside))

    def test_rejects_source_inside_target(self):
        inner = os.path.join(self.target, "来源")
        os.makedirs(inner)
        self.assertIn("来源文件夹在目标文件夹里面", validate_destination(
            inner, self.target))

    def test_rejects_missing_or_closed_target(self):
        missing = os.path.join(self.root, "不存在")
        self.assertIn("打不开了", validate_destination(self.source, missing))
        self.assertIn("还没有选择", validate_destination(self.source, ""))
        self.assertIn("还没有选择来源", validate_destination("", self.target))

    def test_rejects_cross_volume_with_clear_reason(self):
        devices = {self.source: 1, self.target: 2}

        def fake_stat(path):
            return _FakeStat(devices[path])

        reason = validate_destination(self.source, self.target, stat_fn=fake_stat)
        self.assertIn("不在同一个盘", reason)
        self.assertIn("文件都还在原处", reason)
        self.assertIn("在来源所在的盘上另选一个文件夹", reason)
        self.assertIn("分类整理到当前文件夹", reason)

    def test_rejects_linked_target(self):
        """目标本身是符号链接（Windows 上是目录联接）时要求选真实文件夹。"""
        link = os.path.join(self.root, "目标链接")
        try:
            os.symlink(self.target, link, target_is_directory=True)
        except (OSError, NotImplementedError):
            self.skipTest("当前文件系统不支持建目录符号链接")
        reason = validate_destination(self.source, link)
        self.assertIn("链接", reason)
        self.assertIn("真正指向", reason)

    def test_link_like_helper_marks_links_not_plain_dirs(self):
        self.assertFalse(_is_link_like(self.target))
        link = os.path.join(self.root, "普通链接")
        try:
            os.symlink(self.target, link, target_is_directory=True)
        except (OSError, NotImplementedError):
            self.skipTest("当前文件系统不支持建目录符号链接")
        self.assertTrue(_is_link_like(link))

    def test_same_volume_is_injectable_and_tolerant(self):
        self.assertTrue(same_volume(
            self.source, self.target, stat_fn=lambda _p: _FakeStat(7)))
        self.assertFalse(same_volume(
            self.source, self.target, stat_fn=lambda p: _FakeStat(
                1 if p == self.source else 2)))

        def broken(_path):
            raise OSError("gone")

        self.assertFalse(same_volume(self.source, self.target, stat_fn=broken))

    def test_is_within_handles_prefix_traps(self):
        self.assertTrue(is_within("/a/b/c", "/a/b"))
        self.assertTrue(is_within("/a/b", "/a/b"))
        self.assertFalse(is_within("/a/bc", "/a/b"))


class RetargetPlanTests(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp(prefix="ab_dr_plan_")
        self.source = os.path.join(self.root, "来源")
        self.target = os.path.join(self.root, "目标库")
        os.makedirs(self.source)
        os.makedirs(self.target)
        # 放在来源根目录，默认会勾选（放在自有同名子目录里的文件默认不移动）。
        for name in ("笔记.pdf", "作业.pdf", "单词.txt"):
            with open(os.path.join(self.source, name), "w", encoding="utf-8") as f:
                f.write("内容 " + name)
        self.scan = scanner.scan_directory(self.source)

    def tearDown(self):
        shutil.rmtree(self.root, ignore_errors=True)

    def _plan(self):
        return build_plan(
            self.scan, MODE_BY_COURSE_THEN_TYPE, DEFAULT_COURSE_RULES,
            compute_duplicates=False)

    def test_retarget_strips_single_root_prefix_and_records_target(self):
        plan = self._plan()
        for item in plan.items:
            if item.selected:
                self.assertTrue(item.target_rel_path.startswith(TARGET_ROOT))
        retarget_plan(plan, self.target)
        self.assertEqual(os.path.normcase(plan.target_root),
                         os.path.normcase(os.path.abspath(self.target)))
        for item in plan.items:
            self.assertFalse(item.target_rel_path.startswith(TARGET_ROOT))
            self.assertFalse(item.target_dir_rel.startswith(TARGET_ROOT))

    def test_retarget_reuses_existing_target_directories(self):
        plan = self._plan()
        victim = next(i for i in plan.items if i.selected)
        rel_dir = os.path.dirname(
            retarget_plan(plan, self.target).items[
                plan.items.index(victim)].target_rel_path)
        os.makedirs(os.path.join(self.target, rel_dir))
        retarget_plan(plan, self.target)
        # 已有目录不进入「拟新建目录」列表。
        self.assertNotIn(rel_dir, plan.created_dirs)

    def test_retarget_marks_existing_target_file_as_conflict_and_keeps_it(self):
        plan = self._plan()
        victim = next(i for i in plan.items if i.selected)
        stripped = planner._strip_target_root_prefix(victim.target_rel_path)
        existing = os.path.join(self.target, stripped)
        os.makedirs(os.path.dirname(existing), exist_ok=True)
        with open(existing, "w", encoding="utf-8") as f:
            f.write("目标库里的旧文件")
        retarget_plan(plan, self.target)
        changed = next(i for i in plan.items
                       if i.file.rel_path == victim.file.rel_path)
        self.assertTrue(changed.conflict_with_existing)
        self.assertFalse(changed.selected)
        self.assertIn("默认留在原处", changed.rule_applied)
        # 唯一名分配后不会覆盖目标旧文件。
        self.assertNotEqual(
            os.path.normcase(os.path.join(self.target, changed.target_rel_path)),
            os.path.normcase(existing))

    def test_retarget_lists_missing_directories_in_parent_first_order(self):
        plan = self._plan()
        retarget_plan(plan, self.target)
        self.assertTrue(plan.created_dirs)
        for rel in plan.created_dirs:
            self.assertFalse(os.path.isdir(os.path.join(self.target, rel)))
        depths = [rel.count(os.sep) for rel in plan.created_dirs]
        self.assertEqual(depths, sorted(depths))
        self.assertNotIn(TARGET_ROOT, plan.created_dirs)
        self.assertNotIn(TARGET_ROOT, " ".join(plan.created_dirs))

    def test_retarget_to_source_is_a_noop(self):
        plan = self._plan()
        before = [i.target_rel_path for i in plan.items]
        retarget_plan(plan, self.source)
        self.assertEqual(plan.target_root, "")
        self.assertEqual([i.target_rel_path for i in plan.items], before)
        self.assertEqual(plan.created_dirs, [])
        self.assertEqual(os.path.normcase(plan_target_base(plan)),
                         os.path.normcase(os.path.abspath(self.source)))


if __name__ == "__main__":
    unittest.main(verbosity=2)
