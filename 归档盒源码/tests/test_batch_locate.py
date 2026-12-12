"""第一批细节⑤：从结果直接定位本批文件。

要求：结果里「已移动 12 个」可点开按真实去向查看；每组「在文件夹中显示」；
从批次 ID 和实际动作区分已移动/留在原处/失败/未执行；窗口重开也能核对。
"""

from __future__ import annotations

import os
import sys
import tempfile
import unittest
from unittest.mock import patch

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
# 源码运行的默认日志目录就是包根目录，测试要显式挪走，否则会往源码树里写「启动日志.txt」。
os.environ.setdefault(
    "ARCHIVEBOX_LOG_DIR", tempfile.mkdtemp(prefix="archivebox_batch_locate_logs_"))

from PySide6.QtWidgets import QApplication, QPushButton  # noqa: E402

from storage import (  # noqa: E402
    ActionRecord,
    STATUS_CANCELLED,
    STATUS_FAILED,
    STATUS_MOVED,
    STATUS_PLANNED,
    STATUS_SKIPPED,
    STATUS_UNDONE,
    Storage,
)


def _action(source_rel: str, target_rel: str, status: str,
            error: str = "", note: str = "") -> ActionRecord:
    return ActionRecord(
        action_index=0, source_rel=source_rel, target_rel=target_rel,
        source_size=0, source_sha256="", status=status, error=error,
        override_note=note)


class BatchLocateLogicTests(unittest.TestCase):
    def test_action_categories_match_real_statuses(self):
        from batch_locate import action_category
        self.assertEqual(action_category(_action("a.txt", "t/a.txt", STATUS_MOVED)),
                         "moved")
        self.assertEqual(action_category(_action("a.txt", "t/a.txt", STATUS_SKIPPED)),
                         "stayed")
        self.assertEqual(action_category(_action("a.txt", "t/a.txt", STATUS_FAILED)),
                         "failed")
        self.assertEqual(action_category(_action("a.txt", "t/a.txt", STATUS_PLANNED)),
                         "pending")
        self.assertEqual(action_category(_action("a.txt", "t/a.txt", STATUS_CANCELLED)),
                         "pending")
        self.assertEqual(action_category(_action("a.txt", "t/a.txt", STATUS_UNDONE)),
                         "undone")

    def test_build_groups_uses_real_destinations_and_counts(self):
        from batch_locate import build_batch_groups, batch_counts, summary_text
        root = tempfile.mkdtemp(prefix="archivebox_locate_logic_")
        actions = [
            _action("笔记.pdf", "_已整理/课程资料/高数/笔记.pdf", STATUS_MOVED),
            _action("照片.jpg", "_已整理/照片/假期/照片.jpg", STATUS_MOVED),
            _action("旧.docx", "_已整理/课程资料/文档/旧.docx", STATUS_MOVED,
                    note="手动改过名"),
            _action("随手记.txt", "随手记.txt", STATUS_SKIPPED),
            _action("坏.bin", "_已整理/未分类课程/文档/坏.bin", STATUS_FAILED,
                    error="目标磁盘已满"),
            _action("没轮到.txt", "_已整理/未分类课程/文档/没轮到.txt",
                    STATUS_CANCELLED),
        ]
        counts = batch_counts(actions)
        self.assertEqual(counts["moved"], 3)
        self.assertEqual(counts["stayed"], 1)
        self.assertEqual(counts["failed"], 1)
        self.assertEqual(counts["pending"], 1)
        self.assertIn("已移动 3 个", summary_text(counts))
        self.assertIn("失败 1 个", summary_text(counts))

        groups = build_batch_groups(root, actions)
        titles = [group.title for group in groups]
        # 移动成功按真实去向分组：两个不同目标目录 → 两组。
        moved_groups = [g for g in groups if g.category == "moved"]
        self.assertEqual(len(moved_groups), 3)
        self.assertTrue(any("课程资料/高数" in title for title in titles))
        self.assertTrue(any("照片/假期" in title for title in titles))
        # 非移动的按现在的所在地分组，且明确标注分类。
        stayed = [g for g in groups if g.category == "stayed"]
        self.assertEqual(len(stayed), 1)
        self.assertIn("留在原处", stayed[0].title)
        self.assertIn("没有移动", stayed[0].rows[0].detail)
        # 根目录下的文件：组路径为空，但「在文件夹中显示」应指向整理根目录本身。
        self.assertTrue(stayed[0].folder_exists)
        self.assertEqual(os.path.realpath(stayed[0].folder_abs),
                         os.path.realpath(root))
        failed = [g for g in groups if g.category == "failed"]
        self.assertIn("目标磁盘已满", failed[0].rows[0].detail)
        # 组顺序：已移动 → 留在原处 → 失败 → 未执行。
        categories = [g.category for g in groups]
        self.assertEqual(categories,
                         sorted(categories,
                                key=["moved", "stayed", "failed",
                                     "pending", "undone"].index))

    def test_batch_time_is_written_for_people(self):
        from datetime import datetime, timedelta
        from batch_locate import format_batch_time
        now = datetime.now()
        self.assertIn("今天", format_batch_time(
            now.strftime("%Y-%m-%d %H:%M:%S")))
        last_week = now - timedelta(days=7)
        text = format_batch_time(last_week.strftime("%Y-%m-%d %H:%M:%S"))
        self.assertIn("月", text)
        self.assertIn(":", text)
        self.assertEqual(format_batch_time(""), "时间未知")
        # 解析不了的旧格式也不崩，原样显示。
        self.assertEqual(format_batch_time("2026/12/07 19:00"), "2026/12/07 19:00")

    def test_resolve_inside_rejects_escape(self):
        from batch_locate import resolve_inside
        root = tempfile.mkdtemp(prefix="archivebox_locate_root_")
        self.assertTrue(resolve_inside(root, "a/b.txt"))
        self.assertEqual(resolve_inside(root, "../outside.txt"), "")
        self.assertEqual(resolve_inside(root, "/etc/passwd"), "")
        self.assertEqual(resolve_inside(root, ""), "")


class BatchLocateDialogTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def _run_batch(self, root, count=2):
        from scanner import scan_directory
        import planner
        from executor import execute_plan
        for index in range(count):
            with open(os.path.join(root, f"笔记{index + 1}.txt"), "w",
                      encoding="utf-8") as handle:
                handle.write(f"内容 {index}")
        result = scan_directory(root)
        plan = planner.generate_plan(
            result, planner.MODE_BY_COURSE_THEN_TYPE,
            planner.DEFAULT_COURSE_RULES)
        for item in plan.items:
            item.selected = True
        storage = Storage(root)
        executed = execute_plan(plan, storage)
        self.assertGreater(executed.batch_id, 0)
        self.assertEqual(executed.moved, count)
        return storage, executed

    def test_dialog_shows_groups_and_reveals_folder(self):
        from batch_locate import BatchLocateDialog
        root = tempfile.mkdtemp(prefix="archivebox_locate_")
        storage, executed = self._run_batch(root)
        try:
            revealed = []
            dialog = BatchLocateDialog(
                root, executed.batch_id, storage=storage,
                reveal=lambda path: revealed.append(path) or "")
            self.assertIsNotNone(dialog.batch)
            self.assertEqual(dialog.counts["moved"], 2)
            self.assertIn("已移动 2 个", dialog.summary_label.text())
            self.assertEqual(len(dialog._group_buttons), 1)
            button = dialog._group_buttons[0]
            self.assertTrue(button.isEnabled())
            button.click()
            self.app.processEvents()
            self.assertTrue(revealed)
            self.assertTrue(revealed[0].endswith(
                os.path.join("_已整理", "未分类课程", "文档")))
            self.assertIn("已在文件管理器中打开", dialog.feedback_label.text())
            dialog.close()
        finally:
            storage.close()

    def test_dialog_reloads_after_window_reopen(self):
        from batch_locate import BatchLocateDialog
        root = tempfile.mkdtemp(prefix="archivebox_locate_reopen_")
        storage, executed = self._run_batch(root)
        storage.close()
        # 模拟关闭程序后重新打开：新 Storage 从 history.db 重新读取同一批。
        second = Storage(root)
        try:
            dialog = BatchLocateDialog(root, executed.batch_id, storage=second)
            self.assertIsNotNone(dialog.batch)
            self.assertEqual(dialog.batch.batch_id, executed.batch_id)
            self.assertEqual(dialog.counts["moved"], 2)
            self.assertIn("批次 #", dialog.headline_label.text())
            dialog.close()
        finally:
            second.close()

    def test_dialog_reports_missing_batch(self):
        from batch_locate import BatchLocateDialog
        root = tempfile.mkdtemp(prefix="archivebox_locate_missing_")
        storage = Storage(root)
        try:
            dialog = BatchLocateDialog(root, 999, storage=storage,
                                       reveal=lambda path: "")
            self.assertIsNone(dialog.batch)
            self.assertFalse(dialog.error_label.isHidden())
            self.assertIn("没有找到批次 #999", dialog.error_label.text())
            dialog.close()
        finally:
            storage.close()


class BatchLocateMainWindowTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        import main
        self.main = main
        self.window = main.MainWindow()
        self.window.resize(1280, 800)
        self.window.show()
        self.app.processEvents()

    def tearDown(self):
        self.window.close()
        self.window.deleteLater()
        self.app.processEvents()

    def _prepare_batch(self, root):
        from scanner import scan_directory
        from planner import generate_plan
        from executor import execute_plan
        with open(os.path.join(root, "笔记.txt"), "w", encoding="utf-8") as fh:
            fh.write("内容")
        result = scan_directory(root)
        plan = generate_plan(result, self.window.mode, self.window.rules)
        for item in plan.items:
            item.selected = True
        self.window.path_edit.setText(root)
        self.window._accepted_root = root
        self.assertTrue(self.window._reset_for_new_dir(root))
        storage = self.window._storage
        executed = execute_plan(plan, storage)
        return executed

    def test_home_find_last_batch_by_both_names(self):
        root = tempfile.mkdtemp(prefix="归档盒查找-")
        dest = tempfile.mkdtemp(prefix="归档盒去向-")
        target = os.path.join(dest, "课程", "讲义 (2).txt")
        os.makedirs(os.path.dirname(target))
        with open(target, "w", encoding="utf-8") as fh:
            fh.write("虚构文件")
        # 直接准备操作记录，不跑整理、同名冲突或撤销流程。
        with Storage(root) as db:
            db.conn.executemany(
                "INSERT INTO batches(root, mode, status, created_at, target_root) "
                "VALUES (?, 'test', 'done', '2026-12-12', ?)", [(root, dest), (root, dest)])
            db.conn.executemany(
                "INSERT INTO actions(batch_id, action_index, source_rel, target_rel, source_size, "
                "source_sha256, status) VALUES (1, ?, ?, ?, 0, '', 'moved')",
                [(0, "原稿.txt", os.path.relpath(target, dest)), (1, "缺失.txt", "缺失.txt")])
            db.conn.commit()
        window = self.window
        window._home_recent_path = root
        window._sync_home_focus()
        self.assertTrue(window.btn_home_find.isVisible())
        with patch.object(self.main, "_reveal_in_file_manager", return_value="") as reveal:
            window.btn_home_find.click()
            self.app.processEvents()
            dialog = window._batch_locate_dialog
            self.assertEqual(dialog.batch_id, 1)
            self.assertEqual(dialog.counts["moved"], 2)
            for query in ("原稿", "讲义 (2).TXT"):
                dialog.name_filter.setText(query)
                self.assertEqual(dialog.match_label.text(), "找到 1 个")
                labels = [line.text() for line in dialog._row_labels if line.isVisible()]
                self.assertEqual(len(labels), 1)
                self.assertIn("讲义 (2).txt", labels[0])
            locate = next(b for b in dialog.findChildren(QPushButton)
                          if b.text() == "定位文件" and b.isVisible())
            locate.click()
            reveal.assert_called_once_with(os.path.realpath(target))
            dialog.name_filter.setText("缺失")
            self.assertTrue(any(line.isVisible() and "已找不到" in line.text() for line in dialog._row_labels))
            self.assertFalse(any(b.isEnabled() and b.isVisible() and b.text() == "定位文件"
                                 for b in dialog.findChildren(QPushButton)))
            dialog.name_filter.setText("不匹配")
            self.assertIn("没有匹配", dialog.match_label.text())
            self.assertFalse(any(line.isVisible() for line in dialog._row_labels))
            dialog.close()
        self.assertTrue(window._open_recent_space(root))
        self.assertTrue(window.btn_home_find.isVisible())
        window.btn_home_find.click()
        previous = window._batch_locate_dialog
        self.assertTrue(window._open_recent_space(tempfile.mkdtemp(prefix="其他来源-")))
        self.assertFalse(previous.isVisible())
        self.assertFalse(window.btn_home_find.isVisible())

    def test_home_find_missing_history_does_not_create_database(self):
        root = tempfile.mkdtemp(prefix="没有记录-")
        self.window._home_recent_path = root
        self.window._sync_home_focus()
        self.window.btn_home_find.click()
        dialog = self.window._batch_locate_dialog
        self.assertIn("无法读取整理记录", dialog.error_label.text().replace(f"「{root}」的", ""))
        self.assertFalse(os.path.exists(os.path.join(root, ".organizer")))
        dialog.close()

    def test_success_box_has_locate_button(self):
        self.window._show_execute_success("已移动 1 个文件", batch_id=3)
        box = self.window._execute_result_box
        self.assertIsNotNone(box)
        texts = [button.text() for button in box.buttons()]
        self.assertIn("查看这批文件", texts)
        self.assertIn("按批次撤销", texts)
        box.close()

    def test_success_box_opens_target_folder(self):
        root = tempfile.mkdtemp(prefix="archivebox_locate_open_")
        target = os.path.join(root, self.main.TARGET_ROOT)
        os.makedirs(target)
        opened = []
        with patch.object(self.main, "_reveal_in_file_manager",
                          side_effect=opened.append):
            self.window._show_execute_success(
                "已移动 1 个文件", batch_id=3, target_dir=target)
            box = self.window._execute_result_box
            self.assertIsNotNone(box)
            texts = [button.text() for button in box.buttons()]
            self.assertIn("打开整理后的文件夹", texts)
            button = next(b for b in box.buttons()
                          if b.text() == "打开整理后的文件夹")
            button.click()
            self.app.processEvents()
        self.assertEqual(opened, [target])

    def test_show_batch_locate_opens_dialog(self):
        root = tempfile.mkdtemp(prefix="archivebox_locate_window_")
        executed = self._prepare_batch(root)
        self.window._show_batch_locate(executed.batch_id)
        self.app.processEvents()
        dialog = self.window._batch_locate_dialog
        self.assertIsNotNone(dialog)
        self.assertTrue(dialog.isVisible())
        self.assertEqual(dialog.batch.batch_id, executed.batch_id)
        self.assertEqual(dialog.counts["moved"], 1)
        dialog.close()

    def test_partial_failure_keeps_result_box_entries(self):
        """部分失败（又移动成功又有失败）也要走结果框，保留三个入口。"""
        root = tempfile.mkdtemp(prefix="archivebox_partial_")
        self.assertTrue(self.window._reset_for_new_dir(root))
        from executor import ExecuteResult
        result = ExecuteResult(
            moved=1, failed=1, errors=["坏.bin：没有权限"], batch_id=7)
        shown = []

        def _success(text, batch_id=0, target_dir="", batch_root=""):
            shown.append((batch_id, target_dir, text))

        self.window._show_execute_success = _success
        with patch.object(self.main.QMessageBox, "warning") as warning:
            self.window._on_execute_done(result)
        self.assertTrue(shown, "部分失败没有进入结果框")
        self.assertEqual(shown[0][0], 7)
        self.assertIn("失败", shown[0][2])
        warning.assert_not_called()

    def test_history_dialog_locate_button(self):
        root = tempfile.mkdtemp(prefix="archivebox_locate_history_")
        executed = self._prepare_batch(root)
        history = self.main.HistoryDialog(self.window, parent=self.window)
        try:
            history._selected_batch_id = executed.batch_id
            history._refresh_buttons()
            self.assertTrue(history.btn_locate.isEnabled())
            opened = []
            self.window._show_batch_locate = (
                lambda bid, root="": opened.append((bid, root)))
            history._on_locate()
            self.assertEqual(opened, [(executed.batch_id, history.root)])
        finally:
            history.close()


if __name__ == "__main__":
    unittest.main(verbosity=2)
