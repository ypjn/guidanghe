"""整包在跨卷时复制到目标，失败则原文件夹不动。"""

from __future__ import annotations

import os
import shutil
import tempfile
import unittest
from unittest.mock import patch

from executor import _move_package, execute_plan, undo_latest_batch
from planner import MODE_BY_DIRECTION_SEMESTER, generate_plan
from scanner import scan_directory
from storage import Storage


class PackageCrossVolumeTests(unittest.TestCase):
    def _project(self) -> tuple[str, str]:
        root = tempfile.mkdtemp(prefix="archivebox_xvol_")
        self.addCleanup(shutil.rmtree, root, True)
        project = os.path.join(root, "mathorcup")
        os.makedirs(os.path.join(project, ".git"))
        os.makedirs(os.path.join(project, "web"))
        with open(os.path.join(project, "main.py"), "w", encoding="utf-8") as handle:
            handle.write("print(1)\n")
        with open(os.path.join(project, "web", "index.js"), "w", encoding="utf-8") as handle:
            handle.write("console.log(1)\n")
        return root, project

    def test_cross_volume_copies_the_folder_and_undo_puts_it_back(self) -> None:
        root, project = self._project()
        plan = generate_plan(
            scan_directory(root), MODE_BY_DIRECTION_SEMESTER, [])
        package = next(item for item in plan.items if item.file.filename == "mathorcup")
        for item in plan.items:
            item.selected = item is package
        storage = Storage(root)
        self.addCleanup(storage.close)

        def across(_src, _dst):
            return "unsupported", "跨卷"

        with patch("executor._rename_no_replace", side_effect=across):
            executed = execute_plan(plan, storage)
            self.assertEqual(executed.moved, 1, executed.errors)
            moved = os.path.join(root, "_已整理", "项目", "mathorcup")
            self.assertFalse(os.path.exists(project))
            with open(os.path.join(moved, "main.py"), encoding="utf-8") as handle:
                self.assertEqual(handle.read(), "print(1)\n")
            with open(os.path.join(moved, "web", "index.js"), encoding="utf-8") as handle:
                self.assertEqual(handle.read(), "console.log(1)\n")
            undone = undo_latest_batch(storage)
            self.assertEqual(undone.restored, 1, undone.errors_list)
        self.assertTrue(os.path.isfile(os.path.join(project, "main.py")))
        self.assertFalse(os.path.exists(moved))

    def test_existing_target_is_left_untouched(self) -> None:
        root, project = self._project()
        dest = os.path.join(root, "_已整理", "项目", "mathorcup")
        os.makedirs(dest)
        with open(os.path.join(dest, "已经在.txt"), "w", encoding="utf-8") as handle:
            handle.write("别覆盖\n")

        def across(_src, _dst):
            return "unsupported", "跨卷"

        with patch("executor._rename_no_replace", side_effect=across):
            ok, _message, conflict = _move_package(project, dest, root)
        self.assertFalse(ok)
        self.assertTrue(conflict)
        self.assertTrue(os.path.isfile(os.path.join(project, "main.py")))
        with open(os.path.join(dest, "已经在.txt"), encoding="utf-8") as handle:
            self.assertEqual(handle.read(), "别覆盖\n")

    def test_symlink_inside_package_stays_put(self) -> None:
        root, project = self._project()
        outside = os.path.join(root, "外面.txt")
        with open(outside, "w", encoding="utf-8") as handle:
            handle.write("留着\n")
        os.symlink(outside, os.path.join(project, "链接.txt"))
        dest = os.path.join(root, "_已整理", "项目", "mathorcup")
        os.makedirs(os.path.dirname(dest))

        def across(_src, _dst):
            return "unsupported", "跨卷"

        with patch("executor._rename_no_replace", side_effect=across):
            ok, message, _conflict = _move_package(project, dest, root)
        self.assertFalse(ok)
        self.assertIn("符号链接", message)
        self.assertTrue(os.path.isfile(os.path.join(project, "main.py")))
        self.assertFalse(os.path.exists(dest))
        self.assertTrue(os.path.isfile(outside))

    def test_failed_copy_removes_the_partial_target(self) -> None:
        root, project = self._project()
        dest = os.path.join(root, "_已整理", "项目", "mathorcup")
        os.makedirs(os.path.dirname(dest))

        def across(_src, _dst):
            return "unsupported", "跨卷"

        def boom(*_args, **_kwargs):
            raise OSError("磁盘满了")

        with patch("executor._rename_no_replace", side_effect=across), \
                patch("executor._copy_regular_within", side_effect=boom):
            ok, message, _conflict = _move_package(project, dest, root)
        self.assertFalse(ok)
        self.assertIn("原文件夹仍在原处", message)
        self.assertTrue(os.path.isfile(os.path.join(project, "main.py")))
        self.assertFalse(os.path.exists(dest))

    def test_inplace_source_edit_is_not_deleted(self) -> None:
        root, project = self._project()
        source = os.path.join(project, "main.py")
        dest = os.path.join(root, "_已整理", "项目", "mathorcup")
        os.makedirs(os.path.dirname(dest))
        copied = os.path.join(dest, "main.py")

        def across(_src, _dst):
            return "unsupported", "跨卷"

        import executor
        real_copy = executor._copy_regular_within

        def copy_then_edit(src, dst, root_path):
            copied_ids = real_copy(src, dst, root_path)
            if os.path.basename(src) == "main.py":
                before = os.lstat(src)
                with open(src, "w", encoding="utf-8") as handle:
                    handle.write("print(2)\n")
                after = os.lstat(src)
                if (before.st_ino, before.st_dev) != (after.st_ino, after.st_dev):
                    raise AssertionError("原地改写应保持同一个文件")
                if before.st_size != after.st_size:
                    raise AssertionError("这个回归要覆盖长度没变的原地改写")
            return copied_ids

        with patch("executor._rename_no_replace", side_effect=across), \
                patch("executor._copy_regular_within", side_effect=copy_then_edit):
            ok, message, _conflict = _move_package(project, dest, root)
        self.assertFalse(ok)
        self.assertIn("内容", message)
        self.assertIn("请核对两边", message)
        with open(source, encoding="utf-8") as handle:
            self.assertEqual(handle.read(), "print(2)\n")
        with open(copied, encoding="utf-8") as handle:
            self.assertEqual(handle.read(), "print(1)\n")
        with open(os.path.join(project, "web", "index.js"), encoding="utf-8") as handle:
            self.assertEqual(handle.read(), "console.log(1)\n")

    def test_changed_destination_keeps_the_source(self) -> None:
        root, project = self._project()
        source = os.path.join(project, "main.py")
        dest = os.path.join(root, "_已整理", "项目", "mathorcup")
        os.makedirs(os.path.dirname(dest))
        copied = os.path.join(dest, "main.py")

        def across(_src, _dst):
            return "unsupported", "跨卷"

        import executor
        real_copy = executor._copy_regular_within

        def copy_then_rewrite(src, dst, root_path):
            copied_ids = real_copy(src, dst, root_path)
            if os.path.basename(src) == "main.py":
                before = os.lstat(dst)
                with open(dst, "w", encoding="utf-8") as handle:
                    handle.write("print(9)\n")
                after = os.lstat(dst)
                if (before.st_ino, before.st_dev) != (after.st_ino, after.st_dev):
                    raise AssertionError("改目标应保持复制出来的那个文件")
            return copied_ids

        with patch("executor._rename_no_replace", side_effect=across), \
                patch("executor._copy_regular_within", side_effect=copy_then_rewrite):
            ok, message, _conflict = _move_package(project, dest, root)
        self.assertFalse(ok)
        self.assertIn("目标", message)
        self.assertIn("请核对两边", message)
        with open(source, encoding="utf-8") as handle:
            self.assertEqual(handle.read(), "print(1)\n")
        with open(copied, encoding="utf-8") as handle:
            self.assertEqual(handle.read(), "print(9)\n")

    def test_missing_destination_keeps_the_source(self) -> None:
        root, project = self._project()
        source = os.path.join(project, "main.py")
        dest = os.path.join(root, "_已整理", "项目", "mathorcup")
        os.makedirs(os.path.dirname(dest))
        copied = os.path.join(dest, "main.py")

        def across(_src, _dst):
            return "unsupported", "跨卷"

        import executor
        real_copy = executor._copy_regular_within

        def copy_then_remove(src, dst, root_path):
            copied_ids = real_copy(src, dst, root_path)
            if os.path.basename(src) == "main.py":
                os.unlink(dst)
            return copied_ids

        with patch("executor._rename_no_replace", side_effect=across), \
                patch("executor._copy_regular_within", side_effect=copy_then_remove):
            ok, message, _conflict = _move_package(project, dest, root)
        self.assertFalse(ok)
        self.assertIn("不完整", message)
        self.assertTrue(os.path.isfile(source))
        with open(source, encoding="utf-8") as handle:
            self.assertEqual(handle.read(), "print(1)\n")
        self.assertFalse(os.path.exists(copied))


if __name__ == "__main__":
    unittest.main()
