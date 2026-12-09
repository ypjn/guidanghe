"""整理范围：默认只整理所选文件夹第一层，勾选后才连子文件夹一起。

覆盖：
- scanner 只扫第一层时不进入子目录，递归时照旧
- 范围核对用的重扫遵守同一范围参数
- 主界面勾选框与 _plan_scope 同步；改范围立即作废旧预览
"""
from __future__ import annotations

import os
import sys
import tempfile
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
_APP_DIR = tempfile.mkdtemp(prefix="archivebox_scan_scope_")
os.environ["ARCHIVEBOX_APP_DIR"] = _APP_DIR
os.environ["ARCHIVEBOX_LOG_DIR"] = os.path.join(_APP_DIR, "logs")
os.makedirs(os.environ["ARCHIVEBOX_LOG_DIR"], exist_ok=True)

SRC = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if SRC not in sys.path:
    sys.path.insert(0, SRC)

from scanner import rescan_snapshot_detail, scan_directory  # noqa: E402


def build_tree() -> str:
    root = tempfile.mkdtemp(prefix="scope_tree_")
    with open(os.path.join(root, "顶层说明.txt"), "w", encoding="utf-8") as f:
        f.write("顶层")
    sub = os.path.join(root, "子文件夹")
    os.makedirs(sub)
    with open(os.path.join(sub, "深层笔记.txt"), "w", encoding="utf-8") as f:
        f.write("深层")
    return root


class ScannerScopeTests(unittest.TestCase):
    def test_first_level_only_skips_subdirs(self):
        root = build_tree()
        flat = scan_directory(root, include_subdirectories=False)
        self.assertEqual([f.rel_path for f in flat.files], ["顶层说明.txt"])
        deep = scan_directory(root, include_subdirectories=True)
        self.assertEqual(
            sorted(f.rel_path for f in deep.files),
            ["子文件夹/深层笔记.txt", "顶层说明.txt"])

    def test_rescan_honours_scope(self):
        root = build_tree()
        flat, _ = rescan_snapshot_detail(root, include_subdirectories=False)
        deep, _ = rescan_snapshot_detail(root, include_subdirectories=True)
        self.assertEqual(set(flat), {"顶层说明.txt"})
        self.assertIn("子文件夹/深层笔记.txt", deep)


try:
    from PySide6.QtWidgets import QApplication
    from main import MainWindow
except ImportError:  # pragma: no cover
    QApplication = None


@unittest.skipIf(QApplication is None, "PySide6 is not installed")
class WindowScopeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.root = build_tree()
        self.win = MainWindow()
        self.win.path_edit.setText(self.root)
        self.win._reset_for_new_dir(self.root)
        self.app.processEvents()

    def tearDown(self):
        self.win.close()
        self.win.deleteLater()
        self.app.processEvents()

    def test_default_scope_is_recursive(self):
        # 老用户界面默认保持原来的递归扫描；新手第一层整理由勾选框切换
        self.assertTrue(self.win.include_subdirs_check.isChecked())
        self.assertEqual(self.win._plan_scope, "space")
        self.assertTrue(self.win._scan_include_subdirectories())

    def test_unchecking_box_switches_to_first_level(self):
        self.win.include_subdirs_check.setChecked(False)
        self.assertEqual(self.win._plan_scope, "top")
        self.assertFalse(self.win._scan_include_subdirectories())
        self.win.include_subdirs_check.setChecked(True)
        self.assertEqual(self.win._plan_scope, "space")

    def test_scope_change_discards_preview_and_asks_rescan(self):
        self.win.current_plan = object()
        self.win._plan_valid = True
        with patch.object(self.win, "_discard_plan") as discard:
            self.win.include_subdirs_check.setChecked(False)
        discard.assert_called_once()
        self.assertIsNone(self.win.scan_result)
        self.assertIsNone(self.win._full_scan_result)
        self.assertIn("整理范围已变", self.win.invalid_label.text())


if __name__ == "__main__":
    unittest.main()
