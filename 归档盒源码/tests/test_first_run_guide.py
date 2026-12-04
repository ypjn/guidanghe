"""首次打开引导：随状态出现、记住进度、点击转发、打开说明。"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

SRC = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, SRC)

from PySide6.QtCore import QPoint, Qt  # noqa: E402
from PySide6.QtTest import QTest  # noqa: E402
from PySide6.QtWidgets import (  # noqa: E402
    QApplication, QLabel, QLineEdit, QPushButton, QTableWidget, QWidget,
)

APP = QApplication.instance() or QApplication([])

import onboarding_guide  # noqa: E402
import product_prefs  # noqa: E402


class _Plan:
    def __init__(self, total: int):
        self.total = total


class _Host(QWidget):
    def __init__(self):
        super().__init__()
        self.resize(900, 640)
        self.move(137, 91)
        self.path_edit = QLineEdit(self)
        self.path_edit.setGeometry(20, 20, 400, 30)
        self.btn_browse = QPushButton("选择文件夹", self)
        self.btn_browse.setGeometry(430, 20, 100, 30)
        self.btn_scan = QPushButton("扫描", self)
        self.btn_scan.setGeometry(540, 20, 80, 30)
        self.btn_scan.hide()
        self.btn_scan.setEnabled(False)
        self.home_empty = QLabel("先预览文件去向", self)
        self.home_empty.setGeometry(20, 80, 600, 300)
        self.table = QTableWidget(0, 2, self)
        self.table.setGeometry(20, 80, 600, 300)
        self.table.hide()
        self.btn_execute = QPushButton("开始整理", self)
        self.btn_execute.setGeometry(700, 560, 120, 36)
        self.btn_history = QPushButton("操作历史", self)
        self.btn_history.setGeometry(20, 560, 100, 36)
        self.btn_undo = QPushButton("按批次撤销", self)
        self.btn_undo.setGeometry(130, 560, 120, 36)
        self.current_plan = None
        self._plan_valid = False
        self._guide_organize_done = False
        self._execute_confirming = False
        self._working = False
        self._plan_working = False
        self.history_opens = 0
        self.show()
        APP.processEvents()

    def on_history(self):
        self.history_opens += 1

    def set_folder(self):
        self.path_edit.setText("/样本/课程")
        self.btn_scan.show()
        self.btn_scan.setEnabled(True)

    def set_preview(self, rows: int = 2):
        self.set_folder()
        self.current_plan = _Plan(rows)
        self._plan_valid = rows > 0
        if rows > 0:
            self.table.setRowCount(rows)
            self.table.show()
            self.home_empty.hide()
        else:
            self.table.hide()
            self.home_empty.show()

    def guide_scan_reads_body(self) -> str:
        return "扫描会读取文件名和修改时间。当前设置不读取正文。不会移动文件。"


class _IsolatedAppDir(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self._old = os.environ.get("ARCHIVEBOX_APP_DIR")
        os.environ["ARCHIVEBOX_APP_DIR"] = self._tmp.name
        self.host = _Host()

    def tearDown(self):
        guide = getattr(self.host, "_first_run_guide", None)
        if guide is not None:
            guide.close()
        self.host.close()
        self.host.deleteLater()
        if self._old is None:
            os.environ.pop("ARCHIVEBOX_APP_DIR", None)
        else:
            os.environ["ARCHIVEBOX_APP_DIR"] = self._old
        self._tmp.cleanup()


class PrefsTests(_IsolatedAppDir):
    def test_default_shows_guide(self):
        self.assertFalse(product_prefs.load_prefs().guide_dont_show)
        self.assertTrue(onboarding_guide.should_auto_show())

    def test_old_prefs_file_without_key_still_shows(self):
        path = product_prefs.prefs_path()
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as fh:
            json.dump({"version": 1, "folder_watch_enabled": True}, fh)
        self.assertFalse(product_prefs.load_prefs().guide_dont_show)
        self.assertTrue(product_prefs.load_prefs().folder_watch_enabled)
        self.assertEqual(product_prefs.load_prefs().guide_seen, "")
        self.assertFalse(product_prefs.load_prefs().library_trial_enabled)

    def test_dont_show_persists_and_suppresses_auto_show(self):
        product_prefs.set_guide_dont_show(True)
        self.assertTrue(product_prefs.load_prefs().guide_dont_show)
        self.assertFalse(onboarding_guide.should_auto_show())
        self.assertTrue(onboarding_guide.phase_seen("choose"))

    def test_setting_folder_watch_keeps_guide_flag(self):
        product_prefs.set_guide_dont_show(True)
        product_prefs.set_folder_watch_enabled(True)
        self.assertTrue(product_prefs.load_prefs().guide_dont_show)
        self.assertTrue(product_prefs.load_prefs().folder_watch_enabled)


class GuideFlowTests(_IsolatedAppDir):
    def _guide(self):
        guide = onboarding_guide.show_first_run_guide(self.host, force=True)
        APP.processEvents()
        return guide

    def test_empty_home_only_explains_choosing_a_folder(self):
        guide = self._guide()
        self.assertEqual(guide.phase, "choose")
        self.assertIs(guide._current_target(), self.host.path_edit)
        self.assertNotIn("核对", guide._body.text())
        guide._go_next()
        self.assertEqual(guide.phase, "choose")
        self.assertFalse(self.host.home_empty is guide._current_target())

    def test_selected_folder_points_at_scan_and_mentions_settings(self):
        self.host.set_folder()
        guide = self._guide()
        self.assertEqual(guide.phase, "scan")
        self.assertIs(guide._current_target(), self.host.btn_scan)
        self.assertIn("不读取正文", guide._body.text())
        self.assertIn("不会移动文件", guide._body.text())
        guide._go_next()
        self.assertEqual(guide.phase, "scan")

    def test_real_preview_targets_the_table_not_the_empty_panel(self):
        self.host.set_preview(3)
        guide = self._guide()
        self.assertEqual(guide.phase, "review")
        self.assertIs(guide._current_target(), self.host.table)
        self.assertIn("待定", guide._body.text())
        self.assertNotEqual(guide._current_target(), self.host.home_empty)

    def test_empty_plan_is_not_a_preview(self):
        self.host.set_preview(0)
        guide = self._guide()
        self.assertEqual(guide.phase, "scan")
        self.assertIsNot(guide._current_target(), self.host.home_empty)

    def test_finished_organize_offers_history_and_undo(self):
        self.host.set_folder()
        self.host._guide_organize_done = True
        guide = self._guide()
        self.assertEqual(guide.phase, "done")
        labels = [self.host.btn_history.text(), self.host.btn_undo.text()]
        self.assertIn("操作历史", labels)
        clicked = []
        self.host.btn_history.clicked.connect(lambda: clicked.append("history"))
        guide._acknowledge()
        self.assertTrue(onboarding_guide.phase_seen("done"))
        self.assertFalse(onboarding_guide.should_auto_show("done"))

    def test_acknowledge_remembers_without_a_checkbox(self):
        guide = self._guide()
        guide._acknowledge()
        self.assertTrue(guide.finished)
        self.assertTrue(onboarding_guide.phase_seen("choose"))
        self.assertFalse(product_prefs.load_prefs().guide_dont_show)
        self.assertFalse(onboarding_guide.should_auto_show("choose"))
        self.assertTrue(onboarding_guide.should_auto_show("scan"))

    def test_skip_matches_old_dont_show_preference(self):
        guide = self._guide()
        guide._skip()
        self.assertTrue(guide.finished)
        self.assertTrue(product_prefs.load_prefs().guide_dont_show)
        self.assertFalse(onboarding_guide.should_auto_show())

    def test_help_and_auto_share_one_instance(self):
        first = self._guide()
        second = onboarding_guide.show_first_run_guide(self.host, force=True)
        self.assertIs(first, second)

    def test_modal_or_busy_work_defers_the_guide(self):
        self.host._execute_confirming = True
        self.assertIsNone(onboarding_guide.show_first_run_guide(self.host, force=True))
        self.host._execute_confirming = False
        self.host._guide_auto = True
        self.host._working = True
        self.assertIsNone(onboarding_guide.sync_contextual_guide(self.host))
        self.host._working = False
        guide = onboarding_guide.sync_contextual_guide(self.host)
        self.assertIsNotNone(guide)
        self.assertEqual(guide.phase, "choose")

    def test_escape_skips_and_restores_focus(self):
        self.host.path_edit.setFocus()
        APP.processEvents()
        guide = self._guide()
        QTest.keyClick(guide, Qt.Key.Key_Escape)
        APP.processEvents()
        self.assertTrue(guide.finished)
        self.assertTrue(product_prefs.load_prefs().guide_dont_show)
        self.assertIs(APP.focusWidget(), self.host.path_edit)

    def test_click_inside_hole_is_forwarded_to_scan(self):
        self.host.set_folder()
        guide = self._guide()
        clicked = []
        self.host.btn_scan.clicked.connect(lambda: clicked.append(True))
        APP.processEvents()
        center = self.host.btn_scan.geometry().center()
        QTest.mouseClick(guide, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier,
                         QPoint(center))
        APP.processEvents()
        self.assertEqual(clicked, [True])

    def test_hole_matches_control_position(self):
        self.host.set_folder()
        guide = self._guide()
        APP.processEvents()
        hole = guide._hole_rect(self.host.btn_scan)
        self.assertLessEqual(
            abs(hole.center().x() - self.host.btn_scan.geometry().center().x()), 1)
        self.assertLessEqual(
            abs(hole.center().y() - self.host.btn_scan.geometry().center().y()), 1)

    def test_click_outside_hole_is_swallowed(self):
        guide = self._guide()
        clicked = []
        self.host.btn_execute.clicked.connect(lambda: clicked.append(True))
        QTest.mouseClick(guide, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier,
                         QPoint(self.host.btn_execute.geometry().center()))
        APP.processEvents()
        self.assertEqual(clicked, [])
        self.assertFalse(guide.finished)

    def test_state_change_updates_the_same_card(self):
        guide = self._guide()
        self.assertEqual(guide.phase, "choose")
        self.host.set_folder()
        guide.sync_from_host()
        self.assertEqual(guide.phase, "scan")
        self.assertIs(onboarding_guide.show_first_run_guide(self.host), guide)

    def test_done_action_opens_history_and_closes_guide(self):
        self.host._guide_organize_done = True
        guide = self._guide()
        buttons = guide._card.findChildren(QPushButton)
        history = next(btn for btn in buttons if btn.text() == "查看历史")
        history.click()
        APP.processEvents()
        self.assertEqual(self.host.history_opens, 1)
        self.assertTrue(guide.finished)


class OpenBundledDocumentTests(unittest.TestCase):
    """帮助菜单打开说明文件时，Mac 用 open，不能走 xdg-open。"""

    def _main(self):
        import main
        return main

    def test_mac_uses_open(self):
        from unittest.mock import patch
        main = self._main()
        with patch.object(main.sys, "platform", "darwin"), \
             patch.object(main.subprocess, "Popen") as popen:
            main.open_bundled_document("/tmp/使用说明.txt")
        popen.assert_called_once_with(["open", "/tmp/使用说明.txt"])

    def test_windows_uses_startfile(self):
        from unittest.mock import patch
        main = self._main()
        with patch.object(main.sys, "platform", "win32"), \
             patch.object(main.os, "name", "nt"), \
             patch.object(main.os, "startfile", create=True) as startfile, \
             patch.object(main.subprocess, "Popen") as popen:
            main.open_bundled_document(r"C:\使用说明.txt")
        startfile.assert_called_once_with(r"C:\使用说明.txt")
        popen.assert_not_called()

    def test_linux_uses_xdg_open(self):
        from unittest.mock import patch
        main = self._main()
        with patch.object(main.sys, "platform", "linux"), \
             patch.object(main.os, "name", "posix"), \
             patch.object(main.subprocess, "Popen") as popen:
            main.open_bundled_document("/tmp/使用说明.txt")
        popen.assert_called_once_with(["xdg-open", "/tmp/使用说明.txt"])


if __name__ == "__main__":
    unittest.main()
