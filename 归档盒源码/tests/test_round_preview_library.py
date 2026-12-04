"""这一轮分开看两件事。

黑盒：只通过窗口、对话框和执行入口，检查用户能看到的结果。
白盒：按新代码的分支走失败、越界、坏路径和父目录成环。

运行：
  QT_QPA_PLATFORM=offscreen python3 -m unittest tests.test_round_preview_library -v
"""

from __future__ import annotations

import os
import shutil
import sys
import tempfile
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

SRC = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
REPO = os.path.dirname(SRC)
if SRC not in sys.path:
    sys.path.insert(0, SRC)
if REPO not in sys.path:
    sys.path.insert(0, REPO)

from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QApplication, QCheckBox, QMessageBox


def _click_message(label: str) -> None:
    def fire() -> None:
        for widget in QApplication.topLevelWidgets():
            if not isinstance(widget, QMessageBox):
                continue
            for button in widget.buttons():
                if label in button.text():
                    button.click()
                    return
            widget.accept()

    QTimer.singleShot(0, fire)


def _click_until(label: str, tries: int = 80) -> None:
    def fire(left: int = tries) -> None:
        for widget in QApplication.topLevelWidgets():
            if not isinstance(widget, QMessageBox):
                continue
            for button in widget.buttons():
                if label in button.text():
                    button.click()
                    return
        if left > 0:
            QTimer.singleShot(50, lambda: fire(left - 1))

    QTimer.singleShot(0, fire)


def _make_dir_link(src: str, link: str) -> None:
    """建一个目录链接。没有符号链接特权时，Windows 上改用目录联接。"""
    try:
        os.symlink(src, link, target_is_directory=True)
        return
    except OSError as exc:
        text = str(exc)
        denied = (
            getattr(exc, "winerror", None) == 1314
            or "没有所需的特权" in text
            or "required privilege" in text.lower()
        )
        if not denied or os.name != "nt":
            raise
    import subprocess

    created = subprocess.run(
        ["cmd", "/c", "mklink", "/J", link, src],
        capture_output=True, text=True, encoding="utf-8",
        errors="replace", check=False,
    )
    if created.returncode != 0 or not os.path.isdir(link):
        detail = (created.stderr or created.stdout or "").strip()
        raise OSError(detail or "无法创建目录联接")


class PreviewBlackBoxTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="archivebox_round_ui_")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        os.environ["ARCHIVEBOX_APP_DIR"] = os.path.join(self.tmp, "app")
        os.environ["ARCHIVEBOX_LOG_DIR"] = os.path.join(self.tmp, "logs")
        os.environ["ARCHIVEBOX_INDEX_DB"] = os.path.join(self.tmp, "index.db")
        os.makedirs(os.environ["ARCHIVEBOX_LOG_DIR"], exist_ok=True)

    def _plan(self, count: int = 80):
        import main
        from planner import MODE_BY_TYPE, OrganizePlan
        from tests.test_flow_polish import _item

        root = os.path.join(self.tmp, "预览")
        os.makedirs(root)
        items = [
            _item(root, f"仅此{index}.txt", os.path.join("_已整理", "文档"))
            for index in range(count)
        ]
        items[0].action_kind = "keep"
        items[0].selected = False
        return main, root, OrganizePlan(
            root=root, mode=MODE_BY_TYPE, rules=[], items=items)

    def test_user_sees_a_window_selects_all_and_filters(self):
        main, _root, plan = self._plan()
        window = main.MainWindow()
        self.addCleanup(window.close)
        window.current_plan = plan
        window._plan_valid = True
        window.show()
        window.table.resize(480, 96)
        window.table.viewport().resize(480, 90)
        window.table.verticalHeader().setDefaultSectionSize(30)
        self.app.processEvents()
        window._populate_table(plan, reset_filters=True)
        self.app.processEvents()

        drawn = [
            row for row in range(80)
            if window.table.cellWidget(row, 0) is not None
        ]
        self.assertGreater(len(drawn), 0)
        self.assertLess(len(drawn), 80)
        self.assertNotIn(70, drawn)

        for item in plan.items:
            item.selected = False
        plan.items[0].selected = False
        window._populate_table(plan, reset_filters=True)
        window.header_select_all.click()
        self.app.processEvents()
        self.assertFalse(plan.items[0].selected)
        self.assertTrue(plan.items[70].selected)
        keep_box = window.table.cellWidget(0, 0).findChild(QCheckBox)
        self.assertFalse(keep_box.isEnabled())
        self.assertFalse(keep_box.isChecked())

        window.plan_search.setText("仅此79")
        self.app.processEvents()
        self.assertTrue(window.table.isRowHidden(0))
        self.assertFalse(window.table.isRowHidden(79))
        self.assertIsNotNone(window.table.cellWidget(79, 0))
        late = window.table.cellWidget(79, 0).findChild(QCheckBox)
        self.assertTrue(late.isChecked())
        self.assertIsNone(window.table.cellWidget(0, 0))
        window.plan_search.clear()
        plan.items[1].is_package = True
        plan.items[1].file.rel_path = os.path.join("目录", "包")
        plan.items[1].file.filename = "包"
        window._populate_table(plan, reset_filters=True)
        self.assertIs(window._item_for_table_row(1), plan.items[1])
        window.table.item(1, 1).setText("被篡改")
        self.assertIsNone(window._item_for_table_row(1))

    def test_library_button_explains_when_the_folder_is_not_registered(self):
        import main

        root = os.path.join(self.tmp, "未登记")
        os.makedirs(root)
        window = main.MainWindow()
        self.addCleanup(window.close)
        window.show()
        window.path_edit.setText(root)
        seen: list[str] = []

        def grab() -> None:
            for widget in QApplication.topLevelWidgets():
                if isinstance(widget, QMessageBox):
                    seen.append(widget.text())
                    widget.accept()

        QTimer.singleShot(0, grab)
        window.btn_library.click()
        self.app.processEvents()
        self.assertTrue(seen)
        self.assertIn("文件空间", seen[0])
        self.assertFalse(os.path.exists(os.path.join(root, "_已整理")))

    def test_library_button_opens_a_dialog_when_the_library_is_not_configured(self):
        import main
        from index_service import register_space
        from index_store import IndexStore

        root = os.path.join(self.tmp, "已登记")
        os.makedirs(root)
        store = IndexStore(os.environ["ARCHIVEBOX_INDEX_DB"])
        self.addCleanup(store.close)
        register_space(root, "已登记", store=store)
        window = main.MainWindow()
        self.addCleanup(window.close)
        window.show()
        window.path_edit.setText(root)
        window.btn_library.click()
        self.app.processEvents()
        dialog = window._library_dialog
        self.assertIsNotNone(dialog)
        self.assertIn("还没有连上资料库", dialog.status.text())
        self.assertFalse(dialog.btn_sync.isEnabled())
        self.assertFalse(dialog.btn_archive.isEnabled())
        self.assertFalse(dialog.btn_restore.isEnabled())
        dialog.close()


class LibraryDialogBlackBoxTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="archivebox_round_lib_")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        os.environ["ARCHIVEBOX_APP_DIR"] = os.path.join(self.tmp, "app")
        os.environ["ARCHIVEBOX_INDEX_DB"] = os.path.join(self.tmp, "index.db")
        os.environ["ARCHIVEBOX_RECENT_FILE"] = os.path.join(self.tmp, "recent.json")
        self.servers = []

    def tearDown(self):
        for httpd in self.servers:
            try:
                httpd.shutdown()
                httpd.server_close()
            except Exception:
                pass

    def _space(self):
        from index_service import register_space, update_space
        from index_store import IndexStore

        root = os.path.join(self.tmp, "空间")
        os.makedirs(root)
        with open(os.path.join(root, "留下.txt"), "w", encoding="utf-8") as handle:
            handle.write("本地正文\n")
        store = IndexStore(os.environ["ARCHIVEBOX_INDEX_DB"])
        self.addCleanup(store.close)
        spec = register_space(root, "空间", store=store)
        report = update_space(spec.space_id, store=store, read_content=True)
        self.assertTrue(report.completed, report.errors)
        return root, spec

    def _client(self):
        import json
        import urllib.request

        from 资料库.client import LibraryClient
        from 资料库.server import make_server

        httpd = make_server(os.path.join(self.tmp, f"库{len(self.servers)}"))
        self.servers.append(httpd)
        port = httpd.server_address[1]
        request = urllib.request.Request(
            f"http://127.0.0.1:{port}/devices",
            data=json.dumps({"name": "mac"}).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(request, timeout=3) as response:
            device_id = json.loads(response.read().decode("utf-8"))["device_id"]
        return LibraryClient(f"http://127.0.0.1:{port}", device_id)

    def _events(self, dialog) -> list[str]:
        return [dialog.events.item(i).text() for i in range(dialog.events.count())]

    def _trial(self) -> None:
        os.environ["ARCHIVEBOX_LIBRARY_TRIAL"] = "1"
        self.addCleanup(os.environ.pop, "ARCHIVEBOX_LIBRARY_TRIAL", None)

    def _bind(self, spec, root, dataset: str = "dataset-a") -> None:
        from library_state import save_binding
        save_binding(spec.space_id, root, dataset, "我的资料库")

    def _wait_job(self, dialog, seconds: float = 8) -> None:
        import time
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline:
            self.app.processEvents()
            if not dialog._job_running() and not dialog._transfer_busy:
                return
            time.sleep(0.02)
        self.fail("资料库任务没有结束")

    def test_user_records_a_remote_path_then_restores_it(self):
        from library_desktop import LibraryDialog
        from 资料库.directory import directory_node_id

        self._trial()
        root, spec = self._space()
        self._bind(spec, root)
        client = self._client()
        remote = os.path.join(self.tmp, "笔记.txt")
        with open(remote, "w", encoding="utf-8") as handle:
            handle.write("嵌套正文\n")
        client.upload_file(
            remote, node_id=directory_node_id("课程/笔记.txt", "dataset-a"),
            name="课程/笔记.txt")
        dialog = LibraryDialog(root, spec.space_id, client_factory=lambda: client)
        self.addCleanup(dialog.close)
        self.assertIn("连得上", dialog.status.text())
        self.assertIn("我的资料库", dialog.binding_label.text())
        dialog.btn_sync.click()
        self._wait_job(dialog)
        self.assertIn("记下路径（未下载正文）：课程/笔记.txt", self._events(dialog))
        local = os.path.join(root, "课程", "笔记.txt")
        self.assertFalse(os.path.exists(local))

        dialog.btn_restore.click()
        self.assertIn("先在冷文件列表里选一项。", self._events(dialog))
        for row in range(dialog.cold_files.count()):
            if dialog.cold_files.item(row).text() == "课程/笔记.txt":
                dialog.cold_files.setCurrentRow(row)
                break
        _click_message("取回")
        dialog.btn_restore.click()
        self._wait_job(dialog)
        self.assertIn("正文已取回。", self._events(dialog))
        with open(local, encoding="utf-8") as handle:
            self.assertEqual(handle.read(), "嵌套正文\n")

        dialog.btn_archive.click()
        self.app.processEvents()
        self.assertIn("没有归档。本地正文还在。", self._events(dialog))
        self.assertTrue(os.path.isfile(os.path.join(root, "留下.txt")))

    def test_user_can_leave_a_conflict_unresolved(self):
        import json
        import urllib.request

        from library_desktop import LibraryDialog
        from 资料库.client import LibraryClient
        from 资料库.directory import directory_node_id

        self._trial()
        root, spec = self._space()
        self._bind(spec, root)
        client = self._client()
        port = self.servers[-1].server_address[1]
        request = urllib.request.Request(
            f"http://127.0.0.1:{port}/devices",
            data=json.dumps({"name": "另一台"}).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(request, timeout=3) as response:
            other_id = json.loads(response.read().decode("utf-8"))["device_id"]
        other = LibraryClient(f"http://127.0.0.1:{port}", other_id)
        node = directory_node_id("冲突.txt", "dataset-a")
        first = os.path.join(self.tmp, "甲.txt")
        second = os.path.join(self.tmp, "乙.txt")
        with open(first, "w", encoding="utf-8") as handle:
            handle.write("甲版本\n")
        with open(second, "w", encoding="utf-8") as handle:
            handle.write("乙版本\n")
        client.upload_file(first, node_id=node, name="冲突.txt")
        uploaded = other.upload_file(second, node_id=node, name="冲突.txt")
        self.assertTrue(uploaded.conflict)
        dialog = LibraryDialog(root, spec.space_id, client_factory=lambda: client)
        self.addCleanup(dialog.close)
        _click_until("先不选")
        dialog.btn_sync.click()
        self._wait_job(dialog)
        self.assertTrue(any(text.startswith("冲突先留着：") for text in self._events(dialog)))
        self.assertFalse(os.path.exists(os.path.join(root, "冲突.txt")))

    def test_offline_dialog_disables_the_actions(self):
        from library_desktop import LibraryDialog

        root, spec = self._space()
        client = self._client()
        self.servers[-1].shutdown()
        self.servers[-1].server_close()
        dialog = LibraryDialog(root, spec.space_id, client_factory=lambda: client)
        self.addCleanup(dialog.close)
        self.assertIn("连不上", dialog.status.text())
        self.assertFalse(dialog.btn_sync.isEnabled())
        self.assertFalse(dialog.btn_archive.isEnabled())
        self.assertFalse(dialog.btn_restore.isEnabled())
        self.assertTrue(os.path.isfile(os.path.join(root, "留下.txt")))

    def test_busy_organize_blocks_archive_but_restore_stays_available(self):
        from library_desktop import LibraryDialog

        self._trial()
        root, spec = self._space()
        self._bind(spec, root)
        client = self._client()
        dialog = LibraryDialog(
            root, spec.space_id, client_factory=lambda: client, organize_busy=True)
        self.addCleanup(dialog.close)
        self.assertFalse(dialog.btn_sync.isEnabled())
        self.assertFalse(dialog.btn_archive.isEnabled())
        self.assertTrue(dialog.btn_restore.isEnabled())

    def test_archive_stops_when_organize_becomes_busy(self) -> None:
        from PySide6.QtWidgets import QWidget

        from library_desktop import LibraryDialog

        self._trial()
        os.environ["ARCHIVEBOX_LIBRARY_COLD"] = "1"
        self.addCleanup(os.environ.pop, "ARCHIVEBOX_LIBRARY_COLD", None)
        root, spec = self._space()
        self._bind(spec, root)
        client = self._client()
        sample = os.path.join(root, "留下.txt")
        host = QWidget()
        host.task = type("Task", (), {"busy": False})()
        dialog = LibraryDialog(
            root, spec.space_id, host, client_factory=lambda: client)
        self.addCleanup(dialog.close)
        self.addCleanup(host.deleteLater)
        host.task.busy = True
        removed: list[str] = []

        def fake_archive(paths, **kwargs):
            removed.extend(paths)
            return list(paths)

        with patch("library_desktop.large_online_paths", return_value=[sample]), \
                patch("library_desktop.archive_large_files", side_effect=fake_archive):
            dialog.btn_archive.click()
        self.app.processEvents()
        self.assertEqual(removed, [])
        self.assertTrue(os.path.isfile(sample))
        self.assertFalse(dialog.btn_archive.isEnabled())
        self.assertIn("正在整理，先不归档。本地正文还在。", self._events(dialog))


class PackageBlackBoxTests(unittest.TestCase):
    def _project(self) -> tuple[str, str]:
        root = tempfile.mkdtemp(prefix="archivebox_round_pkg_")
        self.addCleanup(shutil.rmtree, root, True)
        project = os.path.join(root, "mathorcup")
        os.makedirs(os.path.join(project, ".git"))
        os.makedirs(os.path.join(project, "空", "再空"))
        with open(os.path.join(project, "main.py"), "w", encoding="utf-8") as handle:
            handle.write("print(1)\n")
        return root, project

    def _select_package(self, root: str):
        from planner import MODE_BY_DIRECTION_SEMESTER, generate_plan
        from scanner import scan_directory

        plan = generate_plan(scan_directory(root), MODE_BY_DIRECTION_SEMESTER, [])
        package = next(item for item in plan.items if item.file.filename == "mathorcup")
        for item in plan.items:
            item.selected = item is package
        return plan

    def test_cross_volume_keeps_empty_directories_and_undoes(self):
        from executor import execute_plan, undo_latest_batch
        from storage import Storage

        root, project = self._project()
        plan = self._select_package(root)
        storage = Storage(root)
        self.addCleanup(storage.close)

        def across(_src, _dst):
            return "unsupported", "跨卷"

        with patch("executor._rename_no_replace", side_effect=across):
            executed = execute_plan(plan, storage)
            self.assertEqual(executed.moved, 1, executed.errors)
            moved = os.path.join(root, "_已整理", "项目", "mathorcup")
            self.assertFalse(os.path.exists(project))
            self.assertTrue(os.path.isdir(os.path.join(moved, "空", "再空")))
            self.assertTrue(os.path.isfile(os.path.join(moved, "main.py")))
            undone = undo_latest_batch(storage)
            self.assertEqual(undone.restored, 1, undone.errors_list)
        self.assertTrue(os.path.isdir(os.path.join(project, "空", "再空")))
        self.assertFalse(os.path.exists(moved))

    def test_special_file_makes_the_package_stay(self):
        from executor import execute_plan
        from storage import Storage

        root, project = self._project()
        plan = self._select_package(root)
        special = os.path.join(project, "管道")
        if hasattr(os, "mkfifo"):
            os.mkfifo(special)
        else:
            target = os.path.join(root, "管道目标")
            os.makedirs(target)
            _make_dir_link(target, special)
        storage = Storage(root)
        self.addCleanup(storage.close)

        def across(_src, _dst):
            return "unsupported", "跨卷"

        with patch("executor._rename_no_replace", side_effect=across):
            executed = execute_plan(plan, storage)
        self.assertEqual(executed.moved, 0)
        self.assertEqual(executed.failed, 1)
        self.assertTrue(any("特殊文件" in err for err in executed.errors))
        self.assertTrue(os.path.isfile(os.path.join(project, "main.py")))
        self.assertFalse(os.path.exists(os.path.join(root, "_已整理", "项目", "mathorcup")))


class PackageWhiteBoxTests(unittest.TestCase):
    def _project(self) -> tuple[str, str]:
        root = tempfile.mkdtemp(prefix="archivebox_round_white_")
        self.addCleanup(shutil.rmtree, root, True)
        project = os.path.join(root, "mathorcup")
        os.makedirs(os.path.join(project, ".git"))
        with open(os.path.join(project, "main.py"), "w", encoding="utf-8") as handle:
            handle.write("print(1)\n")
        return root, project

    def test_failed_source_delete_is_not_recorded_as_moved(self):
        import executor
        from executor import execute_plan
        from storage import STATUS_FAILED, Storage

        root, project = self._project()
        from planner import MODE_BY_DIRECTION_SEMESTER, generate_plan
        from scanner import scan_directory

        plan = generate_plan(scan_directory(root), MODE_BY_DIRECTION_SEMESTER, [])
        package = next(item for item in plan.items if item.file.filename == "mathorcup")
        for item in plan.items:
            item.selected = item is package
        storage = Storage(root)
        self.addCleanup(storage.close)
        real_unlink = executor.os.unlink

        def refuse_source(path):
            if os.path.abspath(path).startswith(os.path.abspath(project)):
                raise OSError("删不掉")
            return real_unlink(path)

        def across(_src, _dst):
            return "unsupported", "跨卷"

        with patch("executor._rename_no_replace", side_effect=across), \
                patch("executor.os.unlink", side_effect=refuse_source):
            executed = execute_plan(plan, storage)
        self.assertEqual(executed.moved, 0)
        self.assertEqual(executed.failed, 1)
        action = storage.get_actions(executed.batch_id)[0]
        self.assertEqual(action.status, STATUS_FAILED)
        self.assertIn("请核对两边", action.error)
        self.assertNotIn("仍在原处", "\n".join(executed.errors))
        moved = os.path.join(root, "_已整理", "项目", "mathorcup")
        self.assertTrue(os.path.isfile(os.path.join(project, "main.py")))
        self.assertTrue(os.path.isfile(os.path.join(moved, "main.py")))

    def test_package_refuses_escape_symlink_and_inner_target(self):
        from executor import _move_package

        root, project = self._project()
        outside = os.path.join(self.tmp if hasattr(self, "tmp") else root, "外面")
        outside = os.path.join(tempfile.gettempdir(), os.path.basename(root) + "-out")
        self.addCleanup(shutil.rmtree, outside, True)
        ok, message, _conflict = _move_package(project, outside, root)
        self.assertFalse(ok)
        self.assertIn("越出", message)
        self.assertFalse(os.path.exists(outside))

        inner = os.path.join(project, "内部")
        ok, message, _conflict = _move_package(project, inner, root)
        self.assertFalse(ok)
        self.assertIn("里面", message)
        self.assertFalse(os.path.exists(inner))

        link = os.path.join(root, "链接包")
        _make_dir_link(project, link)
        ok, message, _conflict = _move_package(
            link, os.path.join(root, "_已整理", "链接包"), root)
        self.assertFalse(ok)
        self.assertIn("不是普通文件夹", message)
        self.assertTrue(os.path.isfile(os.path.join(project, "main.py")))

    def test_partial_source_delete_keeps_the_remaining_file(self) -> None:
        import executor
        from executor import execute_plan
        from planner import MODE_BY_DIRECTION_SEMESTER, generate_plan
        from scanner import scan_directory
        from storage import STATUS_FAILED, Storage

        root, project = self._project()
        with open(os.path.join(project, "第二.txt"), "w", encoding="utf-8") as handle:
            handle.write("第二份\n")
        plan = generate_plan(scan_directory(root), MODE_BY_DIRECTION_SEMESTER, [])
        package = next(item for item in plan.items if item.file.filename == "mathorcup")
        for item in plan.items:
            item.selected = item is package
        storage = Storage(root)
        self.addCleanup(storage.close)
        real_unlink = executor.os.unlink
        seen = {"n": 0}

        def fail_the_second(path):
            if os.path.abspath(path).startswith(os.path.abspath(project)):
                seen["n"] += 1
                if seen["n"] >= 2:
                    raise OSError("第二个删不掉")
            return real_unlink(path)

        def across(_src, _dst):
            return "unsupported", "跨卷"

        with patch("executor._rename_no_replace", side_effect=across), \
                patch("executor.os.unlink", side_effect=fail_the_second):
            executed = execute_plan(plan, storage)
        self.assertEqual(executed.moved, 0)
        self.assertEqual(executed.failed, 1)
        self.assertNotIn("仍在原处", "\n".join(executed.errors))
        self.assertEqual(storage.get_actions(executed.batch_id)[0].status, STATUS_FAILED)
        moved = os.path.join(root, "_已整理", "项目", "mathorcup")
        sources = [
            os.path.join(project, "main.py"),
            os.path.join(project, "第二.txt"),
        ]
        self.assertEqual(sum(os.path.isfile(path) for path in sources), 1)
        self.assertTrue(os.path.isfile(os.path.join(moved, "main.py")))
        self.assertTrue(os.path.isfile(os.path.join(moved, "第二.txt")))

    def test_file_added_during_copy_is_not_deleted(self) -> None:
        import executor
        from executor import execute_plan
        from planner import MODE_BY_DIRECTION_SEMESTER, generate_plan
        from scanner import scan_directory
        from storage import Storage

        root, project = self._project()
        plan = generate_plan(scan_directory(root), MODE_BY_DIRECTION_SEMESTER, [])
        package = next(item for item in plan.items if item.file.filename == "mathorcup")
        for item in plan.items:
            item.selected = item is package
        storage = Storage(root)
        self.addCleanup(storage.close)
        real_copy = executor._copy_regular_within
        planted = os.path.join(project, "后来.txt")

        def copy_then_plant(src, dst, root_path):
            copied = real_copy(src, dst, root_path)
            if not os.path.exists(planted):
                with open(planted, "w", encoding="utf-8") as handle:
                    handle.write("别删\n")
            return copied

        def across(_src, _dst):
            return "unsupported", "跨卷"

        with patch("executor._rename_no_replace", side_effect=across), \
                patch("executor._copy_regular_within", side_effect=copy_then_plant):
            executed = execute_plan(plan, storage)
        self.assertEqual(executed.moved, 0)
        with open(planted, encoding="utf-8") as handle:
            self.assertEqual(handle.read(), "别删\n")

    def test_swapped_target_survives_a_failed_copy(self) -> None:
        import executor
        from executor import execute_plan
        from planner import MODE_BY_DIRECTION_SEMESTER, generate_plan
        from scanner import scan_directory
        from storage import Storage

        root, project = self._project()
        with open(os.path.join(project, "第二.txt"), "w", encoding="utf-8") as handle:
            handle.write("第二份\n")
        plan = generate_plan(scan_directory(root), MODE_BY_DIRECTION_SEMESTER, [])
        package = next(item for item in plan.items if item.file.filename == "mathorcup")
        for item in plan.items:
            item.selected = item is package
        storage = Storage(root)
        self.addCleanup(storage.close)
        real_copy = executor._copy_regular_within
        state = {"n": 0, "first": ""}

        def swap_then_fail(src, dst, root_path):
            state["n"] += 1
            if state["n"] == 1:
                copied = real_copy(src, dst, root_path)
                state["first"] = dst
                return copied
            os.unlink(state["first"])
            with open(state["first"], "w", encoding="utf-8") as handle:
                handle.write("别人的\n")
            raise OSError("第二个失败")

        def across(_src, _dst):
            return "unsupported", "跨卷"

        with patch("executor._rename_no_replace", side_effect=across), \
                patch("executor._copy_regular_within", side_effect=swap_then_fail):
            executed = execute_plan(plan, storage)
        self.assertEqual(executed.moved, 0)
        self.assertTrue(any("仍在原处" in err for err in executed.errors))
        with open(state["first"], encoding="utf-8") as handle:
            self.assertEqual(handle.read(), "别人的\n")
        self.assertTrue(os.path.isfile(os.path.join(project, "main.py")))
        self.assertTrue(os.path.isfile(os.path.join(project, "第二.txt")))


class LibraryWhiteBoxTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="archivebox_round_white_lib_")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        os.environ["ARCHIVEBOX_APP_DIR"] = os.path.join(self.tmp, "app")
        os.environ["ARCHIVEBOX_INDEX_DB"] = os.path.join(self.tmp, "index.db")
        self.servers = []

    def tearDown(self):
        for httpd in self.servers:
            try:
                httpd.shutdown()
                httpd.server_close()
            except Exception:
                pass

    def _space(self):
        from index_service import register_space, update_space
        from index_store import IndexStore

        root = os.path.join(self.tmp, "空间")
        os.makedirs(root)
        with open(os.path.join(root, "留下.txt"), "w", encoding="utf-8") as handle:
            handle.write("本地\n")
        store = IndexStore(os.environ["ARCHIVEBOX_INDEX_DB"])
        self.addCleanup(store.close)
        spec = register_space(root, "空间", store=store)
        report = update_space(spec.space_id, store=store, read_content=True)
        self.assertTrue(report.completed, report.errors)
        return root, spec, store

    def _client(self):
        import json
        import urllib.request

        from 资料库.client import LibraryClient
        from 资料库.server import make_server

        httpd = make_server(os.path.join(self.tmp, f"库{len(self.servers)}"))
        self.servers.append(httpd)
        port = httpd.server_address[1]
        request = urllib.request.Request(
            f"http://127.0.0.1:{port}/devices",
            data=json.dumps({"name": "mac"}).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(request, timeout=3) as response:
            device_id = json.loads(response.read().decode("utf-8"))["device_id"]
        return LibraryClient(f"http://127.0.0.1:{port}", device_id)

    def test_bad_remote_names_are_not_recorded_or_created(self):
        from library_agent import sync_remote
        from library_state import load_cursor

        root, spec, store = self._space()
        client = self._client()
        sample = os.path.join(self.tmp, "样本.txt")
        with open(sample, "w", encoding="utf-8") as handle:
            handle.write("坏名字\n")
        client.upload_file(sample, node_id="abs", name="/tmp/逃逸.txt")
        client.upload_file(sample, node_id="dotdot", name="../逃逸.txt")
        client.upload_file(sample, node_id="nested-dot", name="课程/../../逃逸.txt")
        client.upload_file(sample, node_id="orphan", name="笔记.txt", parent_id="missing")
        synced = sync_remote(client, store, spec.space_id)
        self.assertEqual(synced.added, [])
        self.assertFalse(os.path.exists(os.path.abspath(os.path.join(root, "..", "逃逸.txt"))))
        self.assertFalse(os.path.exists(os.path.join(root, "笔记.txt")))
        self.assertGreater(load_cursor(), 0)
        self.assertEqual(sync_remote(client, store, "不存在的空间").added, [])

    def test_parent_cycle_and_deep_chain_are_dropped(self):
        import urllib.parse

        from library_agent import _remote_rel_path
        from 资料库.blocks import LibraryError
        from 资料库.client import Change

        class Fake:
            def __init__(self, nodes, missing=()):
                self.nodes = nodes
                self.missing = set(missing)

            def _json(self, _method, path):
                node_id = urllib.parse.unquote(path.rsplit("/", 1)[-1])
                if node_id in self.missing:
                    raise LibraryError("没有这个节点")
                return self.nodes[node_id]

        cycle = Change(1, "file", "upsert", {
            "kind": "file", "name": "笔记.txt", "parent_id": "a",
        })
        client = Fake({
            "a": {"name": "甲", "parent_id": "b"},
            "b": {"name": "乙", "parent_id": "a"},
        })
        self.assertIsNone(_remote_rel_path(client, cycle))
        slash = Change(9, "file", "upsert", {
            "kind": "file", "name": "笔记.txt", "parent_id": "slash",
        })
        self.assertIsNone(_remote_rel_path(Fake({
            "slash": {"name": "课程/子", "parent_id": ""},
        }), slash))

        nodes = {f"p{i}": {"name": f"层{i}", "parent_id": f"p{i-1}" if i else ""} for i in range(16)}
        nodes["p0"]["parent_id"] = ""
        deep = Change(2, "file", "upsert", {
            "kind": "file", "name": "叶子.txt", "parent_id": "p15",
        })
        self.assertIsNone(_remote_rel_path(Fake(nodes), deep))
        nodes.pop("p15")
        shallow = Change(3, "file", "upsert", {
            "kind": "file", "name": "叶子.txt", "parent_id": "p14",
        })
        recorded = _remote_rel_path(Fake(nodes), shallow)
        self.assertIsNotNone(recorded)
        self.assertTrue(recorded.endswith("叶子.txt"))
        self.assertNotIn("..", recorded.split("/"))

    def test_bad_index_paths_are_not_archive_or_restore_candidates(self):
        from datetime import datetime

        from index_service import _file_id, _path_key
        from library_desktop import cold_rel_paths, large_online_paths
        from library_heat import MIN_BYTES

        root, spec, store = self._space()
        real = os.path.join(root, "大文件.txt")
        with open(real, "wb") as handle:
            handle.write(b"x" * (MIN_BYTES + 1))
        link = os.path.join(root, "链接.txt")
        cold_link = os.path.join(root, "冷链接.txt")
        anchor = os.path.join(root, "链接目标")
        os.makedirs(anchor)
        _make_dir_link(anchor, link)
        _make_dir_link(anchor, cold_link)
        generation = store.generation(spec.space_id)
        now = datetime.now().isoformat(timespec="seconds")

        def put(rel: str, availability: str, path_for_size: str) -> None:
            key = _path_key(rel)
            store.write_file(generation, {
                "file_id": _file_id(spec.space_id, key),
                "space_id": spec.space_id,
                "rel_path": rel,
                "path_key": key,
                "name": os.path.basename(rel),
                "file_type": "文档",
                "size": MIN_BYTES + 1,
                "mtime_ns": 1,
                "ctime_ns": 0,
                "dev": 0,
                "ino": 0,
                "content_sha256": "",
                "availability": availability,
                "index_state": "metadata",
                "parser_version": 0,
                "indexed_at": now,
                "exclude_reason": "",
                "present": 1,
            })
            del path_for_size

        put("notes/../../outside.txt", "online", real)
        put("../逃逸.txt", "online", real)
        put("链接.txt", "online", link)
        put("../冷逃逸.txt", "cold", real)
        put("冷链接.txt", "cold", cold_link)
        online = large_online_paths(store, spec.space_id, root)
        cold = cold_rel_paths(store, spec.space_id, root)
        self.assertNotIn(os.path.join(root, "..", "逃逸.txt"), online)
        self.assertTrue(all(".." not in path for path in online))
        self.assertNotIn(link, online)
        self.assertTrue(all(".." not in path for path in cold))
        self.assertNotIn("冷链接.txt", cold)

    def test_unknown_choice_is_rejected(self):
        from library_desktop import choose_conflict
        from 资料库.directory import directory_node_id

        _root, _spec, _store = self._space()
        client = self._client()
        sample = os.path.join(self.tmp, "样本.txt")
        with open(sample, "w", encoding="utf-8") as handle:
            handle.write("正文\n")
        node = directory_node_id("样本.txt")
        uploaded = client.upload_file(sample, node_id=node, name="样本.txt")
        self.assertFalse(choose_conflict(client, node, "0" * 64))
        current = client._json("GET", "/nodes/" + node)
        self.assertEqual(current["content_id"], uploaded.content_id)

    def test_network_error_does_not_advance_the_cursor(self) -> None:
        from library_agent import sync_remote
        from library_state import load_cursor
        from 资料库.client import Change

        _root, spec, store = self._space()

        class Offline:
            def pull(self, _since):
                return [Change(4, "n", "upsert", {
                    "kind": "file", "name": "笔记.txt", "parent_id": "gone",
                })]

            def _json(self, _method, _path):
                raise OSError("网络断了")

        synced = sync_remote(Offline(), store, spec.space_id)
        self.assertEqual(synced.added, [])
        self.assertEqual(load_cursor(), 0)

    def test_unresolved_conflict_is_shown_again(self) -> None:
        from library_agent import sync_remote
        from library_desktop import choose_conflict
        from 资料库.directory import directory_node_id

        _root, spec, store = self._space()
        client = self._client()
        import json
        import urllib.request
        from 资料库.client import LibraryClient

        port = self.servers[-1].server_address[1]
        request = urllib.request.Request(
            f"http://127.0.0.1:{port}/devices",
            data=json.dumps({"name": "另一台"}).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(request, timeout=3) as response:
            other_id = json.loads(response.read().decode("utf-8"))["device_id"]
        other = LibraryClient(f"http://127.0.0.1:{port}", other_id)
        node = directory_node_id("冲突.txt")
        first = os.path.join(self.tmp, "甲.txt")
        second = os.path.join(self.tmp, "乙.txt")
        with open(first, "w", encoding="utf-8") as handle:
            handle.write("甲\n")
        with open(second, "w", encoding="utf-8") as handle:
            handle.write("乙\n")
        client.upload_file(first, node_id=node, name="冲突.txt")
        other.upload_file(second, node_id=node, name="冲突.txt")
        first_sync = sync_remote(client, store, spec.space_id)
        self.assertTrue(first_sync.conflicts)
        again = sync_remote(client, store, spec.space_id)
        self.assertEqual(again.conflicts[0]["node_id"], first_sync.conflicts[0]["node_id"])
        self.assertTrue(choose_conflict(
            client, again.conflicts[0]["node_id"], again.conflicts[0]["incoming"]))
        self.assertFalse(sync_remote(client, store, spec.space_id).conflicts)


if __name__ == "__main__":
    unittest.main()
