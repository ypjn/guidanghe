"""首次打开引导：「不再提示」持久化、导航、点击转发。"""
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
    QApplication, QLineEdit, QPushButton, QTableWidget, QWidget,
)

APP = QApplication.instance() or QApplication([])

import onboarding_guide  # noqa: E402
import product_prefs  # noqa: E402


class _Host(QWidget):
    """模拟主窗口：只提供引导需要的四个控件。"""

    def __init__(self):
        super().__init__()
        self.resize(900, 640)
        # 放在非原点位置：坐标换算错误时才会暴露出来
        self.move(137, 91)
        self.path_edit = QLineEdit(self)
        self.path_edit.setGeometry(20, 20, 400, 30)
        self.btn_scan = QPushButton("扫描", self)
        self.btn_scan.setGeometry(430, 20, 80, 30)
        self.table = QTableWidget(3, 2, self)
        self.table.setGeometry(20, 80, 600, 300)
        self.btn_execute = QPushButton("开始整理", self)
        self.btn_execute.setGeometry(700, 560, 120, 36)
        self.show()
        APP.processEvents()


class _IsolatedAppDir(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self._old = os.environ.get("ARCHIVEBOX_APP_DIR")
        os.environ["ARCHIVEBOX_APP_DIR"] = self._tmp.name
        self.host = _Host()

    def tearDown(self):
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

    def test_dont_show_persists_and_suppresses_auto_show(self):
        product_prefs.set_guide_dont_show(True)
        self.assertTrue(product_prefs.load_prefs().guide_dont_show)
        self.assertFalse(onboarding_guide.should_auto_show())

    def test_setting_folder_watch_keeps_guide_flag(self):
        product_prefs.set_guide_dont_show(True)
        product_prefs.set_folder_watch_enabled(True)
        self.assertTrue(product_prefs.load_prefs().guide_dont_show)
        self.assertTrue(product_prefs.load_prefs().folder_watch_enabled)


class GuideFlowTests(_IsolatedAppDir):
    def _guide(self):
        guide = onboarding_guide.FirstRunGuide(
            self.host, onboarding_guide.default_steps(self.host))
        APP.processEvents()
        return guide

    def test_four_steps_and_targets(self):
        steps = onboarding_guide.default_steps(self.host)
        self.assertEqual(len(steps), 5)
        self.assertEqual(steps[0].title, "联网 AI")
        self.assertIsNone(steps[0].target())
        self.assertIs(steps[1].target(), self.host.path_edit)
        self.assertIs(steps[2].target(), self.host.btn_scan)
        self.assertIs(steps[3].target(), self.host.table)
        self.assertIs(steps[4].target(), self.host.btn_execute)

    def test_first_card_can_open_network_ai_without_leaving(self):
        guide = self._guide()
        self.assertEqual(guide._title.text(), "联网 AI")
        self.assertEqual(guide._btn_next.text(), "先去整理")
        self.assertEqual(guide._btn_extra.text(), "配置联网 AI")
        opened = []
        self.host.on_ai_settings = lambda: opened.append(True)
        guide._btn_extra.click()
        self.assertEqual(opened, [True])
        self.assertFalse(guide.finished)
        guide._go_next()
        self.assertEqual(guide.index, 1)
        self.assertEqual(guide._title.text(), "选择文件夹")

    def test_next_prev_and_skip_without_checkbox_keeps_auto_show(self):
        guide = self._guide()
        self.assertEqual(guide.index, 0)
        guide._go_prev()
        self.assertEqual(guide.index, 0)
        guide._go_next()
        guide._go_next()
        self.assertEqual(guide.index, 2)
        guide._skip()
        self.assertTrue(guide.finished)
        self.assertFalse(product_prefs.load_prefs().guide_dont_show)
        self.assertTrue(onboarding_guide.should_auto_show())

    def test_skip_with_checkbox_saves_dont_show(self):
        guide = self._guide()
        guide.set_dont_show_checked(True)
        guide._skip()
        self.assertTrue(product_prefs.load_prefs().guide_dont_show)
        self.assertFalse(onboarding_guide.should_auto_show())

    def test_finish_on_last_step_with_checkbox_saves(self):
        guide = self._guide()
        guide.set_dont_show_checked(True)
        for _ in range(4):
            guide._go_next()
        self.assertEqual(guide.index, 4)
        guide._go_next()  # 最后一步按钮变为「完成」
        self.assertTrue(guide.finished)
        self.assertTrue(product_prefs.load_prefs().guide_dont_show)

    def test_checkbox_alone_does_not_save_until_leaving(self):
        guide = self._guide()
        guide.set_dont_show_checked(True)
        self.assertFalse(product_prefs.load_prefs().guide_dont_show)
        guide._go_next()
        self.assertFalse(product_prefs.load_prefs().guide_dont_show)
        guide._skip()
        self.assertTrue(product_prefs.load_prefs().guide_dont_show)

    def test_escape_skips(self):
        guide = self._guide()
        QTest.keyClick(guide, Qt.Key.Key_Escape)
        self.assertTrue(guide.finished)

    def test_click_inside_hole_is_forwarded_to_control(self):
        guide = self._guide()
        clicked = []
        self.host.btn_scan.clicked.connect(lambda: clicked.append(True))
        guide._go_next()  # 先离开联网 AI
        guide._go_next()  # 高亮「扫描」
        APP.processEvents()
        self.assertEqual(guide.index, 2)
        center = self.host.btn_scan.geometry().center()
        QTest.mouseClick(guide, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier,
                         QPoint(center))
        APP.processEvents()
        self.assertEqual(clicked, [True])

    def test_hole_matches_control_position(self):
        # 回归：遮罩与目标坐标需一致，否则高亮框会偏离真实控件
        guide = self._guide()
        guide._go_next()
        guide._go_next()  # 「扫描」
        APP.processEvents()
        hole = guide._hole_rect(self.host.btn_scan)
        self.assertLessEqual(abs(hole.center().x() - self.host.btn_scan.geometry().center().x()), 1)
        self.assertLessEqual(abs(hole.center().y() - self.host.btn_scan.geometry().center().y()), 1)

    def test_click_outside_hole_is_swallowed(self):
        guide = self._guide()
        clicked = []
        self.host.btn_execute.clicked.connect(lambda: clicked.append(True))
        # 第 1 步高亮路径框，「开始整理」在挖空区域外
        QTest.mouseClick(guide, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier,
                         QPoint(self.host.btn_execute.geometry().center()))
        APP.processEvents()
        self.assertEqual(clicked, [])
        self.assertFalse(guide.finished)

    def test_missing_target_still_renders(self):
        steps = [onboarding_guide.GuideStep("标题", "正文", lambda: None)]
        guide = onboarding_guide.FirstRunGuide(self.host, steps)
        APP.processEvents()
        self.assertEqual(guide.index, 0)
        guide._go_next()  # 最后一步：完成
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
