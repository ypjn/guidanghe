"""新手主线：首页主操作与整页去向选择。

覆盖 DestinationPage 的纯界面状态：
- 来源显示 + 两张等权重卡片（第二张标注下一批）
- 点卡片 / 返回 / 重试信号
- 扫描阶段、已找到多少、当前文件
- 停止申请与已停止分开
- 最后更新时间文案（进度久未刷新）
- 失败状态可重试
"""
from __future__ import annotations

import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ["ARCHIVEBOX_APP_DIR"] = tempfile.mkdtemp(prefix="archivebox_first_use_")
os.environ["ARCHIVEBOX_LOG_DIR"] = os.path.join(
    os.environ["ARCHIVEBOX_APP_DIR"], "logs")
os.makedirs(os.environ["ARCHIVEBOX_LOG_DIR"], exist_ok=True)

SRC = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if SRC not in sys.path:
    sys.path.insert(0, SRC)

from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from first_use import DestinationPage, format_last_update

import main  # noqa: E402


class DestinationPageTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.page = DestinationPage()
        self.page.resize(1000, 700)
        self.page.show()
        QTest.qWait(5)
        self.signals = []
        self.page.backRequested.connect(lambda: self.signals.append("back"))
        self.page.destinationChosen.connect(
            lambda key: self.signals.append(f"choose:{key}"))
        self.page.stopRequested.connect(lambda: self.signals.append("stop"))
        self.page.retryRequested.connect(lambda: self.signals.append("retry"))

    def tearDown(self):
        self.page.hide()
        self.page.deleteLater()
        self.app.processEvents()

    def test_choice_page_shows_source_and_two_equal_cards(self):
        self.page.set_source("/tmp/课程资料")
        self.page.show_choice()
        title = self.page.title_label.text()
        self.assertIn("整理后的文件放在哪里", title)
        self.assertIn("课程资料", self.page.source_label.text())
        self.assertIn("当前文件夹", self.page.card_same.text())
        self.assertIn("其他文件夹", self.page.card_other.text())
        self.assertGreaterEqual(self.page.card_same.minimumHeight(), 88)
        self.assertEqual(self.page.card_same.minimumHeight(),
                         self.page.card_other.minimumHeight())
        self.assertTrue(self.page.card_same.isVisible())
        self.assertTrue(self.page.card_other.isVisible())
        self.assertIn("同一磁盘", self.page.card_other.text())

    def test_choice_click_emits_destination_and_back(self):
        self.page.set_source("/tmp/来源")
        self.page.show_choice()
        QTest.mouseClick(self.page.card_same, Qt.MouseButton.LeftButton)
        QTest.mouseClick(self.page.card_other, Qt.MouseButton.LeftButton)
        self.assertIn("choose:same", self.signals)
        self.assertIn("choose:other", self.signals)
        QTest.mouseClick(self.page.btn_back, Qt.MouseButton.LeftButton)
        self.assertIn("back", self.signals)

    def test_scanning_state_reports_stage_and_found(self):
        self.page.set_source("/tmp/来源")
        self.page.show_scanning()
        self.assertTrue(self.page.scan_panel.isVisible())
        self.page.update_scan("正在读取文件夹", 7, "课程/a.txt")
        self.assertIn("读取文件夹", self.page.stage_label.text())
        self.assertIn("已找到 7 个", self.page.found_label.text())
        self.assertIn("课程/a.txt", self.page.current_label.text())
        self.assertTrue(self.page.btn_stop.isVisible())
        self.assertTrue(self.page.btn_stop.isEnabled())
        QTest.mouseClick(self.page.btn_stop, Qt.MouseButton.LeftButton)
        self.assertIn("stop", self.signals)
        self.assertFalse(self.page.btn_stop.isEnabled())

    def test_stop_requested_and_stopped_are_distinct(self):
        self.page.show_scanning()
        self.page.mark_stop_requested()
        self.assertIn("已申请停止", self.page.stage_label.text())
        self.page.mark_stopped("扫描已停止，没有生成预览。")
        self.assertTrue(self.page.stopped_label.isVisible())
        self.assertIn("已停止", self.page.stopped_label.text())
        self.assertFalse(self.page.btn_stop.isVisible())
        self.assertTrue(self.page.btn_retry.isVisible())

    def test_last_update_text_distinguishes_slow_progress(self):
        self.assertNotIn("最后更新", format_last_update(0.5, "10:00:01"))
        text = format_last_update(9, "10:00:01")
        self.assertIn("最后更新 10:00:01", text)
        self.assertIn("9 秒前", text)

    def test_failed_state_has_retry(self):
        self.page.show_scanning()
        self.page.mark_failed("打不开这个文件夹")
        self.assertTrue(self.page.stopped_label.isVisible())
        self.assertIn("打不开这个文件夹", self.page.stopped_label.text())
        self.assertTrue(self.page.btn_retry.isVisible())
        QTest.mouseClick(self.page.btn_retry, Qt.MouseButton.LeftButton)
        self.assertIn("retry", self.signals)



class MainWindowFirstUseTests(unittest.TestCase):
    """主窗口接线：首页主操作、整页去向、两张卡片、拖入同一入口。"""

    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        import main
        self.main = main
        self.root = tempfile.mkdtemp(prefix="archivebox_src_")
        with open(os.path.join(self.root, "笔记.txt"), "w",
                  encoding="utf-8") as handle:
            handle.write("第一章 极限 导数")
        self.window = main.MainWindow()
        self.window.resize(1280, 800)
        self.window.show()
        self.app.processEvents()

    def tearDown(self):
        self.window.close()
        self.window.deleteLater()
        self.app.processEvents()

    def _choose(self, path):
        with patch.object(self.main, "choose_system_folder",
                          return_value=path):
            self.window.on_browse()
        self.app.processEvents()

    def test_home_has_pick_folder_primary_action(self):
        window = self.window
        self.assertTrue(window.btn_home_primary.isVisible())
        self.assertTrue(window.btn_home_example.isVisible())
        self.assertFalse(window.btn_home_open_result.isVisible())
        self.assertFalse(window.btn_home_undo.isVisible())
        self.assertEqual(window.btn_home_primary.text(), "选择文件夹")
        self.assertIn("先看预览，确认后才移动文件",
                      window.home_empty_title.text())
        self.assertIn("确认之后才移动",
                      window.home_empty_subtitle.text())
        self.assertIn("拖入文件夹", window.home_empty_hint.text())

    def test_choosing_folder_opens_destination_page(self):
        window = self.window
        self._choose(self.root)
        self.assertTrue(window.destination_page.isVisible())
        self.assertEqual(window.destination_page.state(), "choice")
        self.assertIn(os.path.basename(self.root),
                      window.destination_page.source_label.text())
        # 来源保留，且还没有开始扫描
        self.assertEqual(window.path_edit.text(), self.root)
        self.assertIsNone(window.scan_result)
        # 整页盖住主界面时，背后的分栏不能再用键盘/辅助技术操作
        self.assertFalse(window.main_splitter.isEnabled())
        # 旧的步骤引导不能盖在新页面上（会高亮被遮住的控件）
        from onboarding_guide import guide_blocked
        self.assertTrue(guide_blocked(window))
        # 返回后回到首页，主操作仍在，背后分栏恢复
        window.destination_page.btn_back.click()
        self.app.processEvents()
        self.assertFalse(window.destination_page.isVisible())
        self.assertTrue(window.main_splitter.isEnabled())
        self.assertTrue(window.btn_home_primary.isVisible())

    def test_card_same_starts_scan_and_stays_on_page(self):
        window = self.window
        self._choose(self.root)
        calls = []
        window.on_scan = lambda: calls.append("scan") or True
        window.destination_page.card_same.clicked.emit()
        self.app.processEvents()
        self.assertEqual(calls, ["scan"])
        self.assertTrue(window.destination_page.isVisible())
        self.assertEqual(window.destination_page.state(), "scanning")

    def test_card_same_reports_when_scan_cannot_start(self):
        """扫描没启动（例如别处有任务在跑）时页面要说清，不能一直显示「正在扫描」。"""
        window = self.window
        self._choose(self.root)
        window.on_scan = lambda: False
        window.destination_page.card_same.clicked.emit()
        self.app.processEvents()
        self.assertTrue(window.destination_page.isVisible())
        self.assertEqual(window.destination_page.state(), "failed")
        self.assertIn("扫描没有开始",
                      window.destination_page.stopped_label.text())

    def test_hiding_page_stops_the_refresh_timer(self):
        """整页收起后不能继续每秒刷新：之前只 hide 不换状态会泄漏一个 1s 定时器。"""
        window = self.window
        self._choose(self.root)
        window.destination_page.show_scanning()
        self.app.processEvents()
        self.assertTrue(window.destination_page._elapsed_timer.isActive())
        window._leave_destination_page()
        self.app.processEvents()
        self.assertFalse(window.destination_page._elapsed_timer.isActive())

    def test_page_shows_source_name_and_full_path_separately(self):
        window = self.window
        self._choose(self.root)
        page = window.destination_page
        self.assertIn(os.path.basename(self.root), page.source_label.text())
        self.assertNotIn("/", page.source_label.text())
        self.assertEqual(page.source_path_label.text(), self.root)

    def test_card_other_sets_target_and_starts_scan(self):
        window = self.window
        self._choose(self.root)
        other = tempfile.mkdtemp(prefix="archivebox_other_")
        calls = []
        original_on_scan = window.on_scan
        window.on_scan = lambda: calls.append("scan") or True
        try:
            with patch.object(self.main, "choose_system_folder",
                              return_value=other):
                window.destination_page.card_other.clicked.emit()
            self.app.processEvents()
        finally:
            window.on_scan = original_on_scan
        self.assertEqual(calls, ["scan"])
        self.assertEqual(os.path.realpath(window._target_root),
                         os.path.realpath(other))
        self.assertEqual(window.destination_page.state(), "scanning")
        self.assertEqual(window.path_edit.text(), self.root)

    def test_card_other_rejects_overlapping_target(self):
        window = self.window
        self._choose(self.root)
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
        self.assertIn("里面", str(warnings[0][2]))
        self.assertEqual(window._target_root, "")
        self.assertEqual(window.destination_page.state(), "choice")

    def test_card_other_plan_uses_the_chosen_target(self):
        window = self.window
        self._choose(self.root)
        other = tempfile.mkdtemp(prefix="archivebox_target_")
        with patch.object(self.main, "choose_system_folder",
                          return_value=other):
            window.destination_page.card_other.clicked.emit()
        self.assertTrue(_wait_until(
            lambda: window.current_plan is not None and window._plan_valid,
            self.app, timeout=30.0))
        plan = window.current_plan
        self.assertEqual(os.path.realpath(plan.target_root),
                         os.path.realpath(other))
        self.assertFalse(window.destination_page.isVisible())
        self.assertGreater(plan.total, 0)
        for item in plan.items:
            if item.action_kind == "keep":
                continue
            self.assertFalse(
                item.target_rel_path.startswith(self.main.TARGET_ROOT))
            self.assertTrue(item.target_rel_path)
        summary_text = window.plan_summary_label.text()
        self.assertIn("整理到：", summary_text)
        self.assertIn(os.path.abspath(other), summary_text)
        dlg = self.main.ExecuteConfirmDialog(plan.root, plan)
        labels = "\n".join(
            label.text() for label in dlg.findChildren(self.main.QLabel))
        self.assertIn("整理到：", labels)
        self.assertIn(other, labels)
        dlg.close()

    def test_card_other_cancel_keeps_page_and_source(self):
        window = self.window
        self._choose(self.root)
        with patch.object(self.main, "choose_system_folder",
                          return_value=""):
            window.destination_page.card_other.clicked.emit()
        self.app.processEvents()
        self.assertTrue(window.destination_page.isVisible())
        self.assertEqual(window.destination_page.state(), "choice")
        self.assertEqual(window.path_edit.text(), self.root)

    def test_drop_single_folder_uses_same_entry(self):
        from PySide6.QtCore import QMimeData, QPointF, Qt, QUrl
        from PySide6.QtGui import QDropEvent
        window = self.window
        mime = QMimeData()
        mime.setUrls([QUrl.fromLocalFile(self.root)])
        event = QDropEvent(
            QPointF(20.0, 20.0), Qt.DropAction.CopyAction, mime,
            Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier)
        window.dropEvent(event)
        self.app.processEvents()
        self.assertTrue(window.destination_page.isVisible())
        self.assertEqual(window.destination_page.state(), "choice")
        self.assertEqual(os.path.realpath(window.path_edit.text()),
                         os.path.realpath(self.root))

    def test_scan_then_preview_hides_destination_page(self):
        """真实扫描 + 生成预览：整页显示进度，预览出来后自动收起。"""
        window = self.window
        self._choose(self.root)
        with patch.object(self.main, "ScanNoticeDialog"):
            window.destination_page.card_same.clicked.emit()
            done = _wait_until(
                lambda: window.current_plan is not None and window._plan_valid,
                self.app, timeout=20.0)
        self.assertTrue(done, "扫描/生成预览没有在 20 秒内完成")
        self.assertFalse(window.destination_page.isVisible())
        self.assertGreater(window.table.rowCount(), 0)


    def test_nested_folder_is_opt_in_and_changing_scope_invalidates_preview(self):
        window = self.window
        subdir = os.path.join(self.root, "已有课程")
        os.mkdir(subdir)
        with open(os.path.join(subdir, "高等数学笔记.txt"), "w", encoding="utf-8") as f:
            f.write("保留在课程目录")
        self.assertTrue(window._open_recent_space(self.root))
        with patch.object(self.main, "ScanNoticeDialog"):
            for include, count, label in ((False, 1, "仅当前文件夹"), (True, 2, "包含子文件夹")):
                self.assertEqual(window.scan_subfolders.isChecked(), include)
                self.assertTrue(window.on_scan())
                self.assertFalse(window.scan_subfolders.isEnabled())
                self.assertTrue(_wait_until(
                    lambda: window._plan_valid and not window._plan_working and not window._working,
                    self.app, timeout=10.0))
                self.assertEqual(len(window.scan_result.files), count)
                self.assertIn(label, window.scope_label.text())
                self.assertIn(label, window.plan_summary_label.text())
                self.assertIn(label, window._duplicate_scope_note())
                self.assertEqual(window._scope_guard["include_subdirs"], include)
                if not include:
                    window.scan_subfolders.click()
                    self.assertIsNone(window.current_plan)
                    self.assertIsNone(window._scope_guard)
                    self.assertFalse(window.btn_execute.isEnabled())

    def test_zero_movable_files_offers_type_mode_rescue(self):
        """默认分类方式出 0 项可整理时，页面上给一键「换成分类型整理」。"""
        window = self.window
        self._choose(self.root)
        window._leave_destination_page()
        self.app.processEvents()
        from planner import MODE_BY_DIRECTION_SEMESTER, generate_plan
        from scanner import scan_directory
        result = scan_directory(self.root)
        plan = generate_plan(
            result, MODE_BY_DIRECTION_SEMESTER, window.rules)
        self.assertEqual(plan.selected_count, 0)
        index = window.mode_combo.findData(MODE_BY_DIRECTION_SEMESTER)
        window.mode_combo.blockSignals(True)
        window.mode_combo.setCurrentIndex(index)
        window.mode_combo.blockSignals(False)
        window.scan_result = result
        window.current_plan = plan
        window._plan_valid = True
        window._populate_table(plan, reset_filters=True)
        window._update_plan_counts()
        window._refresh_plan_hint()
        self.app.processEvents()
        self.assertIn("没有可移动", window.impact_label.text())
        self.assertTrue(window.plan_hint.isVisible())
        self.assertIn("换成分类型整理", window.plan_hint.text())
        self.assertTrue(window.btn_plan_rescue.isVisible())
        calls = []
        window._generate_and_show_plan = lambda: calls.append("regen")
        window.btn_plan_rescue.click()
        self.app.processEvents()
        self.assertEqual(window.mode_combo.currentData(), "by_type")
        self.assertEqual(calls, ["regen"])

    def test_stop_without_running_task_keeps_state_and_explains(self):
        """没有任务在跑时点「停止」：只解释一句，不要切成「已停止」骗人。"""
        window = self.window
        self._choose(self.root)
        page = window.destination_page
        page.show_scanning()
        window._working = False
        window._plan_working = False
        window._on_destination_stop()
        self.app.processEvents()
        self.assertEqual(page.state(), "scanning")
        self.assertIn("没有正在扫描的任务", page.stage_label.text())

    def test_back_while_scanning_asks_and_can_stop(self):
        """扫描中按「返回」不能静默把任务留在后台：先问，再决定停不停。"""
        window = self.window
        self._choose(self.root)
        window._working = True
        asked = []

        def _ask(*args, **kwargs):
            asked.append(args)
            return self.main.QMessageBox.StandardButton.No

        with patch.object(self.main.QMessageBox, "question",
                          side_effect=_ask):
            window.destination_page.btn_back.click()
            self.app.processEvents()
        self.assertEqual(len(asked), 1)
        self.assertTrue(window.destination_page.isVisible())

        cancelled = []
        window.on_cancel_execute = lambda: cancelled.append("stop")
        with patch.object(self.main.QMessageBox, "question",
                          return_value=self.main.QMessageBox
                          .StandardButton.Yes):
            window.destination_page.btn_back.click()
            self.app.processEvents()
        self.assertEqual(cancelled, ["stop"])
        self.assertFalse(window.destination_page.isVisible())
        window._working = False


class PreviewSummaryTests(unittest.TestCase):
    """预览上方摘要、主按钮数量、确认框里的完整目标与「留在原处」。"""

    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        import main
        self.main = main
        self.root = tempfile.mkdtemp(prefix="archivebox_summary_")
        with open(os.path.join(self.root, "高等数学笔记.txt"), "w",
                  encoding="utf-8") as handle:
            handle.write("第一章 极限 导数 第二章 积分")
        with open(os.path.join(self.root, "随手记.txt"), "w",
                  encoding="utf-8") as handle:
            handle.write("随手记")
        self.window = main.MainWindow()
        self.window.resize(1280, 800)
        self.window.show()
        self.app.processEvents()

    def tearDown(self):
        self.window.close()
        self.window.deleteLater()
        self.app.processEvents()

    def _load_plan(self):
        from scanner import scan_directory
        from planner import generate_plan
        window = self.window
        window.path_edit.setText(self.root)
        window.btn_scan.setEnabled(True)
        self.assertTrue(window._reset_for_new_dir(self.root))
        result = scan_directory(self.root)
        plan = generate_plan(result, window.mode, window.rules)
        window.scan_result = result
        window.current_plan = plan
        window._plan_valid = True
        window._populate_table(plan, reset_filters=True)
        window._update_plan_counts()
        window._update_button_states()
        self.app.processEvents()
        return plan

    def test_summary_shows_source_target_and_files_still_here(self):
        plan = self._load_plan()
        self.assertTrue(self.window.plan_summary_label.isVisible())
        text = self.window.plan_summary_label.text()
        self.assertIn("目前文件还在原处", text)
        self.assertIn("来源：", text)
        self.assertIn(os.path.join(self.root, self.main.TARGET_ROOT), text)

    def test_result_page_keeps_real_counts_until_undo(self):
        from executor import execute_plan, undo_latest_batch
        plan = self._load_plan()
        window = self.window
        for item in plan.items:
            item.selected = item.file.rel_path == "高等数学笔记.txt"
        self.assertEqual((plan.total, plan.selected_count), (2, 1))
        result = execute_plan(plan, window._storage)
        self.assertEqual(result.moved, 1)
        with patch.object(window, "_show_execute_success"):
            window._on_execute_done(result)
        self.assertIsNone(window.current_plan)
        self.assertEqual(window.home_empty_subtitle.text(), "已移动 1 个文件，1 个留在原处。")
        self.assertFalse(window.invalid_label.isVisible())
        self.assertTrue(window.btn_home_open_result.isVisible())
        self.assertTrue(window.btn_home_undo.isVisible())
        self.assertFalse(window.btn_home_example.isVisible())
        with patch.object(window, "_open_target_folder") as open_target:
            window.btn_home_open_result.click()
            open_target.assert_called_once_with(os.path.join(self.root, self.main.TARGET_ROOT))
        undo = undo_latest_batch(window._storage)
        self.assertEqual(undo.restored, 1)
        with patch.object(self.main.QMessageBox, "information"):
            window._on_undo_done(undo)
        self.assertFalse(window.btn_home_open_result.isVisible())
        self.assertFalse(window.btn_home_undo.isVisible())
        self.assertNotIn("已移动", window.home_empty_subtitle.text())

    def _scan_and_move_one(self):
        window = self.window
        self.assertTrue(window._open_recent_space(self.root))
        with patch.object(self.main, "ScanNoticeDialog"):
            self.assertTrue(window.on_scan())
            self.assertTrue(_wait_until(
                lambda: window._plan_valid and not window._plan_working and not window._working, self.app))
        for item in window.current_plan.items:
            item.selected = item.file.rel_path == "高等数学笔记.txt"
        with patch.object(self.main.ExecuteConfirmDialog, "exec", return_value=self.main.QDialog.Accepted), \
                patch.object(window, "_show_execute_success"):
            window.on_execute()
            self.assertTrue(_wait_until(lambda: not window._working and not window._plan_working, self.app))
        self.assertFalse((Path(self.root) / "高等数学笔记.txt").exists())
        self.assertIsNotNone(window._storage.daily_baseline())

    def test_new_files_reopen_cancel_confirm_undo(self):
        from executor import undo_latest_batch
        from utils import sha256_file
        root = Path(self.root)
        protected = root / "原有课程" / "英语四级.txt"
        protected.parent.mkdir()
        protected.write_text("这份绝对不动", encoding="utf-8")
        self._scan_and_move_one()
        self.window.close()
        self.window.deleteLater()
        self.app.processEvents()
        window = self.window = self.main.MainWindow()
        window.resize(1280, 800)
        window.show()
        self.assertTrue(window._open_recent_space(self.root))
        self.assertTrue(window.btn_scan_new.isVisible())
        old = root / "随手记.txt"
        old.write_text("改过的旧文件", encoding="utf-8")
        with patch.object(self.main, "ScanNoticeDialog"):
            window.btn_scan_new.click()
            self.assertTrue(_wait_until(lambda: not window._working, self.app))
            self.assertIn("没有新增", window.home_empty_subtitle.text())
            self.assertIsNone(window.current_plan)
            self.assertFalse(window.btn_execute.isEnabled())
            incoming = root / "高等数学笔记.txt"
            incoming.write_text("相同名字，内容不同，第二章积分", encoding="utf-8")
            paths = [protected, old, incoming]
            before = [sha256_file(str(p)) for p in paths]
            window.btn_scan_new.click()
            self.assertTrue(_wait_until(
                lambda: window._plan_valid and not window._plan_working and not window._working, self.app))
        self.assertEqual([f.rel_path for f in window.scan_result.files], [incoming.name])
        self.assertIn("只整理新增", window.plan_summary_label.text())
        self.assertFalse(window._scope_guard["include_subdirs"])
        window.current_plan.items[0].selected = True
        with patch.object(self.main.ExecuteConfirmDialog, "exec", return_value=self.main.QDialog.Rejected):
            window.on_execute()
        self.assertEqual(before, [sha256_file(str(p)) for p in paths])
        self.assertEqual(window._storage.daily_baseline().batch_id, 1)
        with patch.object(self.main.ExecuteConfirmDialog, "exec", return_value=self.main.QDialog.Accepted), \
                patch.object(window, "_show_execute_success"):
            window.on_execute()
            self.assertTrue(_wait_until(lambda: not window._working, self.app))
        self.assertFalse(incoming.exists())
        baseline = window._storage.daily_baseline()
        self.assertEqual(baseline.batch_id, 2)
        self.assertFalse(baseline.is_new(old.name))
        self.assertTrue(baseline.is_new(incoming.name))
        self.assertNotEqual(window._storage.get_batch(1).actions[0].target_rel,
                            window._storage.get_batch(2).actions[0].target_rel)
        undo = undo_latest_batch(window._storage)
        with patch.object(self.main.QMessageBox, "information"):
            window._on_undo_done(undo)
        self.assertEqual(before, [sha256_file(str(p)) for p in paths])
        self.assertIsNone(window._storage.daily_baseline())

    def test_new_files_never_falls_back_to_all(self):
        window = self.window
        self.assertTrue(window._open_recent_space(self.root))
        with patch.object(self.main.QMessageBox, "information"), patch.object(window, "_start_scan") as scan:
            self.assertFalse(window.on_scan_new())
            scan.assert_not_called()
        self._scan_and_move_one()
        window.scan_subfolders.click()
        self.assertFalse(window.btn_scan_new.isEnabled())
        self.assertFalse(window.on_scan_new())
        other = tempfile.mkdtemp(prefix="different-space-")
        self.assertTrue(window._open_recent_space(other))
        self.assertIsNone(window._daily_baseline)
        with patch.object(self.main.QMessageBox, "information"), patch.object(window, "_start_scan") as scan:
            self.assertFalse(window.on_scan_new())
            scan.assert_not_called()
        self.assertTrue(window._open_recent_space(self.root))
        with window._storage.conn:
            window._storage.conn.execute("UPDATE daily_baseline SET names_json='broken'")
        with patch.object(self.main.QMessageBox, "information"):
            self.assertFalse(window.on_scan_new())

    def test_old_success_cannot_undo_a_different_folder_or_batch(self):
        from unittest.mock import Mock
        self._load_plan()
        with patch.object(self.window, "on_undo") as undo:
            self.window._undo_from_success(Mock(), 1, os.path.dirname(self.root))
            self.window._undo_from_success(Mock(), 99, self.root)
            undo.assert_not_called()

    def test_primary_button_counts_the_files_that_will_move(self):
        plan = self._load_plan()
        self.assertEqual(self.window.btn_execute.text(),
                         f"整理这 {plan.selected_count} 个文件")

    def test_confirm_dialog_shows_full_target_and_staying_files(self):
        plan = self._load_plan()
        dialog = self.main.ExecuteConfirmDialog(plan.root, plan)
        try:
            labels = [w.text() for w in dialog.findChildren(self.main.QLabel)]
        finally:
            dialog.deleteLater()
        joined = "\n".join(labels)
        self.assertIn("整理到：", joined)
        self.assertIn(os.path.join(self.root, self.main.TARGET_ROOT), joined)
        self.assertIn("会移动：", joined)
        self.assertIn("留在原处：", joined)


def _wait_until(predicate, app, timeout=10.0):
    import time
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        app.processEvents()
        if predicate():
            return True
        QTest.qWait(20)
    app.processEvents()
    return predicate()


if __name__ == "__main__":
    unittest.main(verbosity=2)
