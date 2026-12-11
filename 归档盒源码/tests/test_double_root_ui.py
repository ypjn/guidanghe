"""第二批第一切片：双根（整理到其他文件夹）的主界面黑盒测试。

覆盖真实链路：选来源 → 整页选「其他文件夹」→ 扫描/预览 → 确认执行 →
结果框三入口（打开整理后的文件夹 / 按批次撤销 / 查看这批文件）→ 撤销回原处。
"""
from __future__ import annotations

import os
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ["ARCHIVEBOX_APP_DIR"] = tempfile.mkdtemp(prefix="archivebox_dr_ui_")
os.environ["ARCHIVEBOX_LOG_DIR"] = os.path.join(
    os.environ["ARCHIVEBOX_APP_DIR"], "logs")
os.makedirs(os.environ["ARCHIVEBOX_LOG_DIR"], exist_ok=True)

SRC = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if SRC not in sys.path:
    sys.path.insert(0, SRC)

import shiboken6
from PySide6.QtWidgets import QApplication, QDialog

import main  # noqa: E402


def wait_until(predicate, app, timeout=30.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        app.processEvents()
        if predicate():
            return True
        time.sleep(0.02)
    app.processEvents()
    return predicate()


class AutoAcceptDialog:
    """替换执行确认框：直接返回 Accepted，不弹模态。"""

    def __init__(self, *args, **kwargs):
        pass

    def exec(self):
        return QDialog.DialogCode.Accepted


class DoubleRootUiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.main = main
        self.root = tempfile.mkdtemp(prefix="archivebox_dr_src_")
        self.other = tempfile.mkdtemp(prefix="archivebox_dr_dst_")
        with open(os.path.join(self.root, "笔记.txt"), "w",
                  encoding="utf-8") as handle:
            handle.write("第一章 极限 导数")
        self.window = main.MainWindow()
        self.window.resize(1280, 820)
        self.window.show()
        self.app.processEvents()

    def tearDown(self):
        # deleteLater 在没有事件循环收尾时可能留到解释器退出，和 QApplication 的
        # 销毁顺序打架，在 CI 上表现为进程 SIGABRT（exit -6）。这里立即销毁。
        # Windows 上还多一层：QThread 在运行中被销毁会直接 fail-fast
        # （0xC0000409 / "QThread: Destroyed while thread is still running"），
        # 所以先请后台任务停下并等线程真正退出，再删窗口。
        from PySide6.QtCore import QThread
        window = self.window
        for worker in window.findChildren(QThread):
            if not worker.isRunning():
                continue
            for name in ("request_cancel", "cancel"):
                cancel = getattr(worker, name, None)
                if callable(cancel):
                    try:
                        cancel()
                    except Exception:
                        pass
            worker.wait(5000)
            if worker.isRunning():
                worker.terminate()
                worker.wait(1000)
        window.close()
        self.app.processEvents()
        if shiboken6.isValid(window):
            shiboken6.delete(window)
        self.app.processEvents()

    def _choose_source(self):
        with patch.object(self.main, "choose_system_folder",
                          return_value=self.root):
            self.window.on_browse()
        self.app.processEvents()

    def _choose_other(self):
        with patch.object(self.main, "choose_system_folder",
                          return_value=self.other):
            self.window.destination_page.card_other.clicked.emit()
        self.assertTrue(
            wait_until(lambda: self.window.current_plan is not None
                       and self.window._plan_valid, self.app, 30.0),
            "双根扫描/预览没有在 30 秒内完成")

    def _force_all_selected(self):
        plan = self.window.current_plan
        selected = 0
        for item in plan.items:
            if item.action_kind == "keep" or item.skipped:
                continue
            item.selected = True
            selected += 1
        self.assertGreater(selected, 0, "测试数据里没有可移动的文件")
        self.window._populate_table(plan, reset_filters=False)
        self.window._update_plan_counts()
        self.window._update_button_states()
        self.app.processEvents()

    def test_execute_to_other_folder_then_locate_and_undo(self):
        window = self.window
        self._choose_source()
        self._choose_other()
        self.assertFalse(window.destination_page.isVisible())
        self.assertEqual(os.path.realpath(window._target_root),
                         os.path.realpath(self.other))
        self._force_all_selected()

        messages = []
        with patch.object(self.main, "ExecuteConfirmDialog",
                          AutoAcceptDialog), \
                patch.object(self.main.QMessageBox, "information",
                             side_effect=lambda *a, **k: messages.append(a)), \
                patch.object(self.main.QMessageBox, "warning",
                             side_effect=lambda *a, **k: messages.append(a)):
            window.on_execute()
            done = wait_until(
                lambda: not window.task.busy
                and getattr(window, "_execute_result_box", None) is not None,
                self.app, 30.0)
        self.assertTrue(done, "双根执行没有在 30 秒内结束")

        # 文件真的到了另一个文件夹，没有 S 前缀 _已整理 套层。
        moved = []
        for dirpath, _dirnames, filenames in os.walk(self.other):
            for name in filenames:
                moved.append(os.path.join(dirpath, name))
        self.assertEqual(len(moved), 1)
        self.assertFalse(os.path.exists(os.path.join(self.root, "笔记.txt")))
        self.assertNotIn(f"{os.sep}_已整理{os.sep}", moved[0])
        batch = window._storage.get_latest_batch()
        self.assertEqual(os.path.realpath(batch.target_root),
                         os.path.realpath(self.other))

        # 结果框保留三入口。
        box = window._execute_result_box
        texts = [button.text() for button in box.buttons()]
        self.assertIn("打开整理后的文件夹", texts)
        self.assertIn("按批次撤销", texts)
        self.assertIn("查看这批文件", texts)

        # 「查看这批文件」按真实目标分组，顶部写清来源与整理到。
        window._show_batch_locate(batch.batch_id, root=self.root)
        dialog = window._batch_locate_dialog
        self.assertIsNotNone(dialog)
        self.assertEqual(os.path.realpath(dialog.target_base),
                         os.path.realpath(self.other))
        self.assertIn("整理到：", dialog.headline_label.text())
        self.assertTrue(any(
            os.path.realpath(self.other) in os.path.realpath(row.full_path)
            for group in dialog._groups for row in group.rows))
        dialog.close()

        # 撤销：文件回到来源，目标文件夹不残留本次文件。
        # 撤销确认框是实例 QMessageBox + exec()，这里只把 exec 换成「自动点
        # 接受按钮」，避免离屏测试卡在模态框上。
        box.close()
        real_box = self.main.QMessageBox

        def auto_exec(message_box):
            for button in message_box.buttons():
                if (message_box.buttonRole(button)
                        == real_box.ButtonRole.AcceptRole):
                    message_box._auto_clicked = button
                    break
            return 0

        def auto_clicked(message_box):
            return getattr(message_box, "_auto_clicked", None)

        with patch.object(self.main.QMessageBox, "exec", auto_exec), \
                patch.object(self.main.QMessageBox, "clickedButton",
                             auto_clicked), \
                patch.object(self.main.QMessageBox, "question",
                             return_value=real_box.StandardButton.Yes), \
                patch.object(self.main.QMessageBox, "information",
                             side_effect=lambda *a, **k: None), \
                patch.object(self.main.QMessageBox, "warning",
                             side_effect=lambda *a, **k: None):
            window.on_undo()
            restored = wait_until(
                lambda: os.path.exists(os.path.join(self.root, "笔记.txt"))
                and not any(files for _d, _s, files in os.walk(self.other)),
                self.app, 30.0)
        self.assertTrue(restored, "双根撤销没有把文件放回来源")

    def test_other_folder_choice_keeps_page_when_invalid(self):
        window = self.window
        self._choose_source()
        inside = os.path.join(self.root, "资料库")
        os.makedirs(inside, exist_ok=True)
        warnings = []
        with patch.object(self.main, "choose_system_folder",
                          return_value=inside), \
                patch.object(self.main.QMessageBox, "warning",
                             side_effect=lambda *a, **k: warnings.append(a)):
            window.destination_page.card_other.clicked.emit()
        self.app.processEvents()
        self.assertEqual(len(warnings), 1)
        self.assertEqual(window._target_root, "")
        self.assertTrue(window.destination_page.isVisible())
        self.assertEqual(window.destination_page.state(), "choice")


if __name__ == "__main__":
    unittest.main()
