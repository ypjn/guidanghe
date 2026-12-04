"""整包在跨卷时复制到目标，失败则原文件夹不动。"""

from __future__ import annotations

import os
import shutil
import subprocess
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
        link = os.path.join(project, "链接.txt")
        try:
            os.symlink(outside, link)
        except OSError as exc:
            text = str(exc)
            denied = (
                getattr(exc, "winerror", None) == 1314
                or "没有所需的特权" in text
                or "required privilege" in text.lower()
            )
            if not denied or os.name != "nt":
                raise
            target = os.path.join(root, "外面目录")
            os.makedirs(target)
            created = subprocess.run(
                ["cmd", "/c", "mklink", "/J", link, target],
                capture_output=True, text=True, encoding="utf-8",
                errors="replace", check=False,
            )
            if created.returncode != 0 or not os.path.isdir(link):
                detail = (created.stderr or created.stdout or "").strip()
                self.fail(detail or "无法创建目录联接")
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


if __name__ == "__main__":
    unittest.main()
