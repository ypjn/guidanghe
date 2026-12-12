"""整理范围核对：执行前重扫必须能发现预览之后的范围变化，且拿不到基准时拒绝执行。

复现（Windows 原生验收）：预览 12 个文件后新增 1 个文件，旧预览仍能执行。
这里只使用临时样例目录。
"""

from __future__ import annotations

import os
import shutil
import sys
import tempfile
import subprocess
import threading
import types
import unittest
from unittest import mock

SRC = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, SRC)

os.environ.setdefault("ARCHIVEBOX_LOG_DIR", tempfile.mkdtemp(prefix="scope_log_"))
import scanner  # noqa: E402


def _plan(root, rels=()):
    """测试用计划替身：源与目标都用 rel（与真实计划的 rel_path / target_rel_path 形式一致）。"""
    items = [types.SimpleNamespace(file=types.SimpleNamespace(rel_path=rel),
                                   target_rel_path=rel, skipped=False)
             for rel in rels]
    return types.SimpleNamespace(root=root, items=items)


def _write(path: str, text: str) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(text)


class ScopeSnapshotTest(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp(prefix="scope_fp_")
        _write(os.path.join(self.root, "2026秋 高等数学 作业 1.txt"), "a")
        _write(os.path.join(self.root, "资料 夹", "讲义 2.txt"), "bb")

    def tearDown(self):
        shutil.rmtree(self.root, ignore_errors=True)

    def _snap(self, **kw):
        return scanner.rescan_snapshot(self.root, **kw)

    def test_same_tree_gives_same_fingerprint(self):
        first = scanner.scope_fingerprint(scanner.scan_directory(self.root))
        self.assertEqual(first, scanner.scope_fingerprint(
            scanner.scan_directory(self.root)))

    def test_added_deleted_resized_are_detected(self):
        before = self._snap()
        _write(os.path.join(self.root, "新增.txt"), "new")
        added, removed, changed = scanner.scope_diff(before, self._snap())
        self.assertEqual(added, ["新增.txt"])
        self.assertEqual(removed, [])
        self.assertEqual(changed, [])

        before = self._snap()
        os.remove(os.path.join(self.root, "2026秋 高等数学 作业 1.txt"))
        added, removed, changed = scanner.scope_diff(before, self._snap())
        self.assertEqual(removed, ["2026秋 高等数学 作业 1.txt"])
        self.assertEqual(added, [])

        before = self._snap()
        _write(os.path.join(self.root, "资料 夹", "讲义 2.txt"), "cccccccc")
        added, removed, changed = scanner.scope_diff(before, self._snap())
        self.assertEqual(changed, [os.path.join("资料 夹", "讲义 2.txt")])

    def test_app_internal_directory_is_not_scope(self):
        before = self._snap()
        _write(os.path.join(self.root, ".organizer", "history.db"), "x")
        self.assertEqual(before, self._snap())

    def test_office_lock_files_are_not_scope(self):
        before = self._snap()
        _write(os.path.join(self.root, "~$报告.docx"), "lock")
        _write(os.path.join(self.root, ".~lock.表格.ods#"), "lock")
        self.assertEqual(before, self._snap())

    def test_intake_scope_uses_only_selected_paths(self):
        selected = os.path.join(self.root, "2026秋 高等数学 作业 1.txt")
        before = self._snap(only_paths=[selected])
        _write(os.path.join(self.root, "其他 新文件.txt"), "new")
        self.assertEqual(before, self._snap(only_paths=[selected]))
        os.remove(selected)
        self.assertNotEqual(before, self._snap(only_paths=[selected]))

    def test_scope_diff_reports_sorted_lists(self):
        old = {"b.txt": (1, 1), "a.txt": (1, 1), "c.txt": (1, 1)}
        new = {"a.txt": (2, 1), "d.txt": (1, 1), "e.txt": (1, 1)}
        added, removed, changed = scanner.scope_diff(old, new)
        self.assertEqual(added, ["d.txt", "e.txt"])
        self.assertEqual(removed, ["b.txt", "c.txt"])
        self.assertEqual(changed, ["a.txt"])

    def test_cancelled_rescan_skips_project_root_probe(self):
        # P2-3：取消后不再整棵树探测项目根（之前会再走一遍且不可取消）
        event = threading.Event()
        event.set()
        with mock.patch.object(scanner, "_find_all_project_roots",
                               side_effect=AssertionError("不应探测")) as probe:
            snap = scanner.rescan_snapshot(self.root, cancel_event=event)
        probe.assert_not_called()
        self.assertIsInstance(snap, dict)

    def test_lock_files_are_skipped_by_scan_not_planned(self):
        # 审核待确认项：~$ 锁文件以前会被当成普通文件规划并移动
        _write(os.path.join(self.root, "~$报告.docx"), "lock")
        result = scanner.scan_directory(self.root)
        names = [os.path.basename(f.rel_path) for f in result.files]
        self.assertNotIn("~$报告.docx", names)
        reasons = [s.skipped_reason for s in result.skipped
                   if os.path.basename(s.abs_path) == "~$报告.docx"]
        self.assertEqual(len(reasons), 1)
        self.assertIn("锁文件", reasons[0])

    def test_rescan_reports_progress(self):
        seen = []
        scanner.rescan_snapshot(self.root, progress_cb=lambda n, name: seen.append(n))
        self.assertTrue(seen, "核对阶段应汇报已检查的文件数")


class ExecuteScopeGuardTest(unittest.TestCase):
    """主窗口的范围守卫：无记录、根目录不一致、未变化、新增、取消五种情况。

    直接调用 MainWindow 的方法，传入只带必要属性的替身对象，不建窗口。
    """

    @classmethod
    def setUpClass(cls):
        try:
            import main  # noqa: F401
        except Exception as exc:  # 缺少 PySide6 等环境依赖时跳过
            raise unittest.SkipTest(f"无法导入 main：{exc}")
        cls.main = main

    def setUp(self):
        self.root = tempfile.mkdtemp(prefix="scope_guard_")
        _write(os.path.join(self.root, "a.txt"), "a")
        self.plan = _plan(self.root, ["a.txt"])
        self.win = types.SimpleNamespace(_scope_guard=None)

    def tearDown(self):
        shutil.rmtree(self.root, ignore_errors=True)

    def _guard_from_scan(self):
        result = scanner.scan_directory(self.root)
        self.main.MainWindow._set_scope_guard(
            self.win, self.root, None, [], result)

    def _check(self, cancel=None):
        check = self.main.MainWindow._build_scope_check(self.win, self.plan)
        return check(cancel)

    def test_no_record_refuses(self):
        status, message = self._check()
        self.assertEqual(status, "refuse")
        self.assertIn("没有可核对的扫描记录", message)

    def test_root_mismatch_refuses(self):
        self._guard_from_scan()
        other = types.SimpleNamespace(root=os.path.join(self.root, "别处"))
        check = self.main.MainWindow._build_scope_check(self.win, other)
        status, message = check(None)
        self.assertEqual(status, "refuse")
        self.assertIn("不是这个整理空间", message)

    def test_unchanged_scope_is_ok(self):
        self._guard_from_scan()
        self.assertEqual(self._check(), ("ok", ""))

    def test_top_level_check_uses_the_original_scope(self):
        _write(os.path.join(self.root, "已有课程", "不动.txt"), "x")
        result = scanner.scan_directory(self.root, include_subdirs=False)
        self.assertEqual([f.rel_path for f in result.files], ["a.txt"])
        self.main.MainWindow._set_scope_guard(self.win, self.root, None, [], result)
        _write(os.path.join(self.root, "已有课程", "新增.txt"), "y")
        with mock.patch.object(self.main, "rescan_snapshot_detail",
                               wraps=scanner.rescan_snapshot_detail) as check:
            self.assertEqual(self._check(), ("ok", ""))
            self.assertFalse(check.call_args.kwargs["include_subdirs"])
        self.assertEqual(len(scanner.rescan_snapshot(self.root, include_subdirs=False)), 1)
        self.assertEqual(len(scanner.rescan_snapshot(self.root, include_subdirs=True)), 3)
        _write(os.path.join(self.root, "新增.txt"), "z")
        self.assertEqual(self._check()[0], "refuse")

    def test_added_file_refuses_and_names_it(self):
        self._guard_from_scan()
        _write(os.path.join(self.root, "2026秋 高等数学 作业 4.txt"), "new")
        status, message = self._check()
        self.assertEqual(status, "refuse")
        self.assertIn("没有移动任何文件", message)
        self.assertIn("新增 1 个", message)
        self.assertIn("2026秋 高等数学 作业 4.txt", message)

    def test_lock_file_does_not_refuse(self):
        self._guard_from_scan()
        _write(os.path.join(self.root, "~$报告.docx"), "lock")
        self.assertEqual(self._check(), ("ok", ""))

    def test_cancel_before_compare_is_cancelled_not_refused(self):
        self._guard_from_scan()
        _write(os.path.join(self.root, "新增.txt"), "new")
        event = threading.Event()
        event.set()
        self.assertEqual(self._check(event), ("cancelled", ""))

    def test_unrelated_added_file_does_not_refuse(self):
        # 计划只涉及根目录的 a.txt；别的文件夹里新增文件与本计划无关，不应让用户重做勾选
        self._guard_from_scan()
        _write(os.path.join(self.root, "下载", "别的.txt"), "new")
        self.assertEqual(self._check(), ("ok", ""))

    def test_removed_plan_source_refuses(self):
        self._guard_from_scan()
        os.remove(os.path.join(self.root, "a.txt"))
        status, message = self._check()
        self.assertEqual(status, "refuse")
        self.assertIn("删除 1 个", message)

    def test_added_file_in_plan_directory_refuses(self):
        _write(os.path.join(self.root, "大二上", "待整理", "旧.md"), "old")
        self.plan = _plan(self.root, ["大二上/待整理/旧.md"])
        self._guard_from_scan()
        _write(os.path.join(self.root, "大二上", "待整理", "新.md"), "new")
        status, message = self._check()
        self.assertEqual(status, "refuse")
        self.assertIn("新.md", message)

    def test_read_error_is_unverified_not_refused(self):
        self._guard_from_scan()
        with mock.patch.object(self.main, "rescan_snapshot_detail",
                               return_value=({}, ["无读取权限: 某文件夹"])):
            status, message = self._check()
        self.assertEqual(status, "unverified")
        self.assertIn("读取失败", message)
        self.assertNotIn("删除", message)

    def test_error_already_in_baseline_does_not_block(self):
        result = scanner.scan_directory(self.root)
        result.errors.append("无读取权限: 旧问题")
        self.main.MainWindow._set_scope_guard(
            self.win, self.root, None, [], result)
        with mock.patch.object(self.main, "rescan_snapshot_detail",
                               return_value=(scanner.scope_snapshot(result),
                                             ["无读取权限: 旧问题"])):
            self.assertEqual(self._check(), ("ok", ""))

    def test_refresh_within_follows_current_intake(self):
        # 清单改过、用同一次扫描重新生成预览时，守卫的范围必须跟着当前清单走
        old = [os.path.join(self.root, "下载")]
        new = [os.path.join(self.root, "桌面")]
        win = types.SimpleNamespace(
            _scope_guard={"within": old}, _plan_scope="intake",
            intake=types.SimpleNamespace(paths=lambda: new))
        self.main.MainWindow._refresh_scope_within(win)
        self.assertEqual(win._scope_guard["within"], [os.path.realpath(p) for p in new])
        win._plan_scope = "space"
        self.main.MainWindow._refresh_scope_within(win)
        self.assertIsNone(win._scope_guard["within"])

    def test_detail_lists_at_most_five_paths(self):
        self._guard_from_scan()
        for i in range(7):
            _write(os.path.join(self.root, f"新 {i}.txt"), "n")
        status, message = self._check()
        self.assertEqual(status, "refuse")
        self.assertIn("另有 2 个", message)

    def test_content_change_alone_does_not_refuse_guard(self):
        # 与 S615/S616 一致：确认后改了内容，守卫不整批拒绝，由执行器按 SHA 跳过该文件
        _write(os.path.join(self.root, "b.txt"), "bbb")
        self._guard_from_scan()
        _write(os.path.join(self.root, "b.txt"), "changed content!!")
        self.assertEqual(self._check(), ("ok", ""))

    def test_ai_origin_message_points_to_ai_entry(self):
        result = scanner.scan_directory(self.root)
        self.main.MainWindow._set_scope_guard(
            self.win, self.root, None, [], result, origin="ai")
        _write(os.path.join(self.root, "新增.txt"), "new")
        status, message = self._check()
        self.assertEqual(status, "refuse")
        self.assertIn("AI 管家", message)

    def test_intake_guard_ignores_changes_outside_selected_paths(self):
        inside = os.path.join(self.root, "清单")
        self.plan = _plan(self.root, ["清单/选中.txt", "下载/已选.txt"])
        _write(os.path.join(inside, "选中.txt"), "x")
        _write(os.path.join(self.root, "下载", "已选.txt"), "y")
        result = scanner.scan_directory(self.root)
        self.main.MainWindow._set_scope_guard(
            self.win, self.root, None, [], result, within=[inside])
        # 清单之外新增文件：不影响这份预览
        _write(os.path.join(self.root, "下载", "别的.txt"), "new")
        self.assertEqual(self._check(), ("ok", ""))
        # 清单之内新增文件：拒绝
        _write(os.path.join(inside, "新加的.txt"), "new")
        status, message = self._check()
        self.assertEqual(status, "refuse")
        self.assertIn("新加的.txt", message)

    def test_forget_snapshot_clears_scan_and_guard(self):
        # P2-2：整理后 / 被拒绝后，旧扫描结果不能再用来「重新生成预览」
        self._guard_from_scan()
        self.win.scan_result = object()
        self.win._full_scan_result = object()
        self.main.MainWindow._forget_scan_snapshot(self.win)
        self.assertIsNone(self.win._scope_guard)
        self.assertIsNone(self.win.scan_result)
        self.assertIsNone(self.win._full_scan_result)


class ScopeGuardAliasTest(unittest.TestCase):
    """P2-1：通过别名路径（联接点）打开的空间，扫描与守卫重扫必须用同一套路径写法。"""

    @classmethod
    def setUpClass(cls):
        try:
            import main  # noqa: F401
        except Exception as exc:
            raise unittest.SkipTest(f"无法导入 main：{exc}")
        cls.main = main

    def setUp(self):
        self.base = tempfile.mkdtemp(prefix="scope_alias_")
        self.real = os.path.join(self.base, "real")
        _write(os.path.join(self.real, "a.txt"), "a")
        _write(os.path.join(self.real, "keep", "k.txt"), "keep")
        self.alias = os.path.join(self.base, "alias")
        if os.name == "nt":
            proc = subprocess.run(["cmd", "/c", "mklink", "/J", self.alias, self.real],
                                  capture_output=True)
            if proc.returncode != 0:
                shutil.rmtree(self.base, ignore_errors=True)
                raise unittest.SkipTest("无法创建联接点（mklink /J）")
        else:
            os.symlink(self.real, self.alias)
        self.win = types.SimpleNamespace(_scope_guard=None)

    def tearDown(self):
        if os.name == "nt" and os.path.isdir(self.alias):
            # 联接点只删除链接本身，不递归进入目标目录
            subprocess.run(["cmd", "/c", "rmdir", self.alias], capture_output=True)
        shutil.rmtree(self.base, ignore_errors=True)

    def test_guard_through_alias_root_with_alias_protect_is_ok(self):
        protect = [(os.path.join(self.alias, "keep"), "manual", "手动保护")]
        scan = scanner.scan_directory(self.alias, protect_dirs=protect)
        self.assertFalse(any("keep" in f.rel_path for f in scan.files),
                         "保护目录里的文件不应进入扫描结果")
        self.main.MainWindow._set_scope_guard(
            self.win, self.alias, None, protect, scan)
        plan = _plan(self.real, ["a.txt"])  # 计划根可能是真实路径
        check = self.main.MainWindow._build_scope_check(self.win, plan)
        self.assertEqual(check(None), ("ok", ""))

    def test_intake_scope_through_alias_root_uses_real_paths(self):
        # 清单路径存的是真实路径；守卫根经由别名打开。两边都要按真实路径比较，
        # 否则清单内的新增会被误判为清单之外而放行。
        selected_dir = os.path.join(self.real, "keep")
        scan = scanner.scan_directory(self.alias)
        self.main.MainWindow._set_scope_guard(
            self.win, self.alias, None, None, scan, within=[selected_dir])
        self.assertEqual(self.main.MainWindow._build_scope_check(
            self.win, _plan(self.real, ["keep/k.txt"]))(None), ("ok", ""))
        # 清单之外（根目录下）的新增：不得出现在说明里
        _write(os.path.join(self.real, "下载", "别的.txt"), "x")
        _write(os.path.join(self.real, "keep", "新加.txt"), "new")
        status, message = self.main.MainWindow._build_scope_check(
            self.win, _plan(self.real, ["keep/k.txt"]))(None)
        self.assertEqual(status, "refuse")
        self.assertIn("新加.txt", message)
        self.assertNotIn("别的.txt", message)

    def test_guard_root_is_checked_by_real_path(self):
        scan = scanner.scan_directory(self.alias)
        self.main.MainWindow._set_scope_guard(self.win, self.alias, None, None, scan)
        plan = _plan(self.real, ["a.txt"])
        check = self.main.MainWindow._build_scope_check(self.win, plan)
        self.assertEqual(check(None), ("ok", ""))


class OnScopeChangedStandInTest(unittest.TestCase):
    """_on_scope_changed / _discard_plan 的界面行为，用替身对象检查（不建窗口）。"""

    @classmethod
    def setUpClass(cls):
        try:
            import main  # noqa: F401
        except Exception as exc:
            raise unittest.SkipTest(f"无法导入 main：{exc}")
        cls.main = main

    def _win(self):
        main = self.main
        win = types.SimpleNamespace(
            current_plan=types.SimpleNamespace(items=[], root=""), _plan_valid=True, _ambiguity_item=None,
            table=mock.Mock(), _plan_materialized=set(),
            _reset_plan_filters=mock.Mock(), _invalidate_duplicate_cache=mock.Mock(),
            invalid_label=mock.Mock(), _update_button_states=mock.Mock(),
            _close_pending=False, _closing=False,
            _scope_guard={"root": "x"}, scan_result=object(), _full_scan_result=object(),
            _status=mock.Mock(),
        )
        win.statusBar = lambda: win._status
        win._forget_scan_snapshot = lambda: main.MainWindow._forget_scan_snapshot(win)
        win._discard_plan = lambda m: main.MainWindow._discard_plan(win, m)
        win._on_scope_changed = lambda m: main.MainWindow._on_scope_changed(win, m)
        return win

    def test_unchecked_items_are_carried_across_refusal(self):
        win = self._win()
        win._close_pending = True  # 不弹窗，只检查记录
        win.current_plan = types.SimpleNamespace(root="", items=[
            types.SimpleNamespace(file=types.SimpleNamespace(rel_path="a.txt"),
                                  skipped=True, selected=True),
            types.SimpleNamespace(file=types.SimpleNamespace(rel_path="b.txt"),
                                  skipped=False, selected=False),
            types.SimpleNamespace(file=types.SimpleNamespace(rel_path="c.txt"),
                                  skipped=False, selected=True),
        ])
        win._on_scope_changed(self.main.SCOPE_CHANGED_MESSAGE)
        # 跳过与未勾选分开记录：未勾选的 b.txt 不能被当成用户跳过
        self.assertEqual(win._carry_skipped_rels, ["a.txt"])
        self.assertEqual(win._carry_unchecked_rels, ["b.txt"])
        self.assertEqual(win._carry_skipped_source, "scope")

    def test_multiline_message_label_shows_first_line_only(self):
        win = self._win()
        message = self.main.SCOPE_CHANGED_MESSAGE + "\n\n变化内容：新增 1 个。\n  · 新.txt"
        with mock.patch.object(self.main.QMessageBox, "warning") as warn:
            win._on_scope_changed(message)
        label_text = win.invalid_label.setText.call_args[0][0]
        self.assertNotIn("\n", label_text)
        self.assertIn("新增或删除了文件", label_text)
        warn.assert_called_once()
        self.assertIn("新.txt", warn.call_args[0][2])  # 完整说明仍在弹窗里

    def test_refusal_clears_scan_and_status_says_not_executed(self):
        win = self._win()
        with mock.patch.object(self.main.QMessageBox, "warning"):
            win._on_scope_changed(self.main.SCOPE_CHANGED_MESSAGE)
        self.assertIsNone(win.scan_result)
        self.assertIsNone(win._full_scan_result)
        status = win._status.showMessage.call_args[0][0]
        self.assertIn("整理未执行", status)
        self.assertNotIn("已取消", status)


class ScopeRelevanceTest(unittest.TestCase):
    """哪些范围变化会影响计划：只看计划涉及的文件与它们所在的目录，子目录不算。"""

    def setUp(self):
        plan = _plan("/", ["A/source.txt"])
        self.rels, self.dirs = scanner.plan_scope_keys(plan)

    def test_unrelated_folder_added_is_not_relevant(self):
        self.assertFalse(scanner.change_affects_plan(
            os.path.join("B", "x.txt"), self.rels, self.dirs, added=True))

    def test_plan_folder_added_is_relevant(self):
        self.assertTrue(scanner.change_affects_plan(
            os.path.join("A", "new.txt"), self.rels, self.dirs, added=True))

    def test_nested_subfolder_added_is_not_relevant(self):
        self.assertFalse(scanner.change_affects_plan(
            os.path.join("A", "sub", "x.txt"), self.rels, self.dirs, added=True))

    def test_removed_only_when_plan_file(self):
        self.assertTrue(scanner.change_affects_plan(
            os.path.join("A", "source.txt"), self.rels, self.dirs, added=False))
        self.assertFalse(scanner.change_affects_plan(
            os.path.join("A", "other.txt"), self.rels, self.dirs, added=False))

    def test_added_at_plan_target_is_relevant(self):
        plan = types.SimpleNamespace(items=[types.SimpleNamespace(
            file=types.SimpleNamespace(rel_path="A/source.txt"),
            target_rel_path=os.path.join("C", "t.txt"), skipped=False)])
        rels, dirs = scanner.plan_scope_keys(plan)
        self.assertTrue(scanner.change_affects_plan(
            os.path.join("C", "t.txt"), rels, dirs, added=True))


class PlanSelectionScopeTest(unittest.TestCase):
    """只有会被移动的项（已勾选、未跳过）才定义与计划相关的范围（F2/F5）。"""

    def test_unselected_and_skipped_items_do_not_count(self):
        def item(rel, selected=True, skipped=False):
            return types.SimpleNamespace(
                file=types.SimpleNamespace(rel_path=rel), target_rel_path=rel,
                selected=selected, skipped=skipped)
        plan = types.SimpleNamespace(items=[
            item(os.path.join("A", "source.txt")),
            item(os.path.join("A", "unchecked.txt"), selected=False),
            item(os.path.join("B", "skipped.txt"), skipped=True),
        ])
        rels, dirs = scanner.plan_scope_keys(plan)
        self.assertFalse(scanner.change_affects_plan(
            os.path.join("A", "unchecked.txt"), rels, dirs, added=False))
        self.assertFalse(scanner.change_affects_plan(
            os.path.join("B", "skipped.txt"), rels, dirs, added=False))
        self.assertTrue(scanner.change_affects_plan(
            os.path.join("A", "source.txt"), rels, dirs, added=False))


class ScopeInDirsTest(unittest.TestCase):
    def test_folder_contains_itself_and_subfolders_but_not_prefix_siblings(self):
        folder = [scanner.scope_key("A")]
        self.assertTrue(scanner.scope_in_dirs(os.path.join("A", "x.txt"), folder))
        self.assertTrue(scanner.scope_in_dirs(os.path.join("A", "sub", "x.txt"), folder))
        self.assertFalse(scanner.scope_in_dirs(os.path.join("AB", "x.txt"), folder))

    def test_root_scope_contains_everything(self):
        self.assertTrue(scanner.scope_in_dirs(os.path.join("any", "x.txt"), [""]))


class SearchScopeTest(unittest.TestCase):
    """搜索对话框确认时只核对计划涉及的目录（不整盘重扫），且与主窗口同一套相关性规则。"""

    @classmethod
    def setUpClass(cls):
        try:
            import search_dialog
        except Exception as exc:
            raise unittest.SkipTest(f"无法导入 search_dialog：{exc}")
        cls.search_dialog = search_dialog

    def setUp(self):
        self.root = tempfile.mkdtemp(prefix="search_scope_")
        _write(os.path.join(self.root, "下载", "x.txt"), "x")
        _write(os.path.join(self.root, "大二上", "待整理", "旧.md"), "old")

    def tearDown(self):
        shutil.rmtree(self.root, ignore_errors=True)

    def _changes(self, snapshot, plan):
        win = types.SimpleNamespace(
            _pending_plan=plan, _pending_root=self.root,
            _pending_scope_dirs=scanner.plan_scope_keys(plan)[1])
        added, removed, _errors = self.search_dialog.SearchDialog._pending_scope_changes(
            win, snapshot, scanner.scope_diff, scanner.rescan_snapshot_detail,
            scanner.scope_in_dirs, scanner.plan_scope_keys, scanner.change_affects_plan,
            scanner.scope_key)
        return added, removed

    def test_only_plan_folders_are_checked(self):
        snapshot = scanner.scope_snapshot(scanner.scan_directory(self.root))
        plan = _plan(self.root, [os.path.join("大二上", "待整理", "旧.md")])
        self.assertEqual(self._changes(snapshot, plan), ([], []))
        _write(os.path.join(self.root, "下载", "new.txt"), "new")
        self.assertEqual(self._changes(snapshot, plan), ([], []))
        _write(os.path.join(self.root, "大二上", "待整理", "新.md"), "new")
        added, removed = self._changes(snapshot, plan)
        self.assertEqual(added, [os.path.join("大二上", "待整理", "新.md")])
        self.assertEqual(removed, [])
        os.remove(os.path.join(self.root, "大二上", "待整理", "旧.md"))
        added, removed = self._changes(snapshot, plan)
        self.assertEqual(removed, [os.path.join("大二上", "待整理", "旧.md")])


class SearchTargetFolderTest(unittest.TestCase):
    """回归（审核 P1）：目标目录（_已整理/...）里本来就有文件时，确认不能被误判为范围变化。"""

    @classmethod
    def setUpClass(cls):
        try:
            import search_dialog
        except Exception as exc:
            raise unittest.SkipTest(f"无法导入 search_dialog：{exc}")
        cls.search_dialog = search_dialog

    def setUp(self):
        self.root = tempfile.mkdtemp(prefix="search_target_")
        _write(os.path.join(self.root, "下载", "x.txt"), "x")
        self.target_dir = os.path.join("_已整理", "课程", "2026秋", "作业")
        _write(os.path.join(self.root, self.target_dir, "旧.txt"), "old")
        self.plan = types.SimpleNamespace(root=self.root, items=[
            types.SimpleNamespace(
                file=types.SimpleNamespace(rel_path=os.path.join("下载", "x.txt")),
                target_rel_path=os.path.join(self.target_dir, "x.txt"),
                skipped=False, selected=True)])

    def tearDown(self):
        shutil.rmtree(self.root, ignore_errors=True)

    def _baseline(self):
        return self.search_dialog.build_scope_baseline(self.root, self.plan)

    def _changes(self, baseline):
        snapshot, errors, dirs = baseline
        win = types.SimpleNamespace(
            _pending_plan=self.plan, _pending_root=self.root, _pending_scope_dirs=dirs)
        return self.search_dialog.SearchDialog._pending_scope_changes(
            win, snapshot, scanner.scope_diff, scanner.rescan_snapshot_detail,
            scanner.scope_in_dirs, scanner.plan_scope_keys, scanner.change_affects_plan,
            scanner.scope_key, baseline_errors=errors)

    def test_existing_files_in_target_folder_are_not_changes(self):
        self.assertEqual(self._changes(self._baseline()), ([], [], []))

    def test_new_file_in_target_folder_is_still_detected(self):
        baseline = self._baseline()
        _write(os.path.join(self.root, self.target_dir, "新.txt"), "new")
        added, removed, errors = self._changes(baseline)
        self.assertTrue(any("新.txt" in rel for rel in added), added)
        self.assertEqual(removed, [])


class CarriedSkipTest(unittest.TestCase):
    """拒绝或拖放后带过来的跳过记录：只在同一整理空间内套用，套用一次即清空（F3）。"""

    @classmethod
    def setUpClass(cls):
        try:
            import main
        except Exception as exc:
            raise unittest.SkipTest(f"无法导入 main：{exc}")
        cls.main = main

    def setUp(self):
        self.root = tempfile.mkdtemp(prefix="carry_skip_")

    def tearDown(self):
        shutil.rmtree(self.root, ignore_errors=True)

    def _make_plan(self):
        return _plan(self.root, ["a.txt", "b.txt"])

    def test_applies_to_same_space_and_clears_record(self):
        win = types.SimpleNamespace(_carry_skipped_rels=["a.txt"],
                                    _carry_skipped_root=self.root,
                                    _carry_skipped_source="scope")
        plan = self._make_plan()
        self.assertEqual(self.main.MainWindow._apply_carried_skips(win, plan), (1, 0))
        self.assertTrue(plan.items[0].skipped)
        self.assertFalse(plan.items[1].skipped)
        self.assertEqual(win._carry_skipped_rels, [])
        self.assertIsNone(win._carry_skipped_root)

    def test_other_space_is_not_applied(self):
        other = tempfile.mkdtemp(prefix="carry_other_")
        self.addCleanup(shutil.rmtree, other, True)
        win = types.SimpleNamespace(_carry_skipped_rels=["a.txt"],
                                    _carry_skipped_root=other,
                                    _carry_skipped_source="scope")
        plan = self._make_plan()
        self.assertEqual(self.main.MainWindow._apply_carried_skips(win, plan), (0, 0))
        self.assertFalse(plan.items[0].skipped)
        self.assertEqual(win._carry_skipped_rels, [])

    def test_no_record_applies_nothing(self):
        win = types.SimpleNamespace(_carry_skipped_rels=[], _carry_skipped_root=None)
        self.assertEqual(self.main.MainWindow._apply_carried_skips(win, self._make_plan()), (0, 0))

    def test_unchecked_restored_without_marking_skipped(self):
        win = types.SimpleNamespace(_carry_skipped_rels=[], _carry_unchecked_rels=["b.txt"],
                                    _carry_skipped_root=self.root, _carry_skipped_source="scope")
        plan = self._make_plan()
        plan.items[1].selected = True
        plan.items[1].ambiguity = "待你确认"
        self.assertEqual(self.main.MainWindow._apply_carried_skips(win, plan), (0, 1))
        b = plan.items[1]
        self.assertFalse(b.selected)
        self.assertFalse(b.skipped)  # 不锁成「跳过」，用户仍可以重新勾选
        self.assertEqual(b.ambiguity, "待你确认")  # 歧义问题保留，等用户回答
        self.assertEqual(win._carry_unchecked_rels, [])


class SearchPrepareFlowTest(unittest.TestCase):
    """端到端：prepare_organize 建立的基准，与确认时的重扫口径一致（审核 P1 的真实数据流）。"""

    @classmethod
    def setUpClass(cls):
        try:
            import search_dialog
        except Exception as exc:
            raise unittest.SkipTest(f"无法导入 search_dialog：{exc}")
        cls.sd = search_dialog

    def setUp(self):
        self.root = tempfile.mkdtemp(prefix="search_flow_")
        _write(os.path.join(self.root, "下载", "x.txt"), "x")

    def tearDown(self):
        shutil.rmtree(self.root, ignore_errors=True)

    def _win(self):
        hit = types.SimpleNamespace(rel_path=os.path.join("下载", "x.txt"),
                                    space_id="s1", availability="online")
        return types.SimpleNamespace(
            understood=types.SimpleNamespace(action="organize"),
            hits=[hit],
            results=types.SimpleNamespace(currentRow=lambda: -1),
            current_hit=lambda: hit,
            store=types.SimpleNamespace(get_space=lambda sid: types.SimpleNamespace(
                root=self.root, space_id="s1", volume_id="")),
            status=mock.Mock(),
            _pending_plan=None, _pending_root="", _pending_space_id="",
            _pending_snapshot=None)

    def _confirm_changes(self, win):
        ws = types.SimpleNamespace(
            _pending_plan=win._pending_plan, _pending_root=self.root,
            _pending_scope_dirs=win._pending_scope_dirs)
        return self.sd.SearchDialog._pending_scope_changes(
            ws, win._pending_snapshot, scanner.scope_diff, scanner.rescan_snapshot_detail,
            scanner.scope_in_dirs, scanner.plan_scope_keys, scanner.change_affects_plan,
            scanner.scope_key, baseline_errors=win._pending_scan_errors)

    def test_target_folder_with_existing_files_does_not_refuse(self):
        first = self._win()
        kept, notes = self.sd.SearchDialog.prepare_organize(first)
        self.assertTrue(kept, notes)
        target_dirs = {os.path.dirname(os.path.join(self.root, item.target_rel_path))
                       for item in kept}
        for d in target_dirs:
            _write(os.path.join(d, "旧.txt"), "old")
        win = self._win()
        self.sd.SearchDialog.prepare_organize(win)  # 基准在目标目录已有文件之后建立
        self.assertEqual(self._confirm_changes(win), ([], [], []))

    def test_new_file_in_target_folder_after_prepare_is_refused(self):
        first = self._win()
        kept, _notes = self.sd.SearchDialog.prepare_organize(first)
        target_dirs = {os.path.dirname(os.path.join(self.root, item.target_rel_path))
                       for item in kept}
        for d in target_dirs:
            _write(os.path.join(d, "旧.txt"), "old")
        win = self._win()
        self.sd.SearchDialog.prepare_organize(win)
        for d in target_dirs:
            _write(os.path.join(d, "新.txt"), "new")
        added, removed, _errors = self._confirm_changes(win)
        self.assertTrue(any("新.txt" in rel for rel in added), added)


class SearchMixedCaseTest(unittest.TestCase):
    """搜索对话框：文件夹名大小写不同不算范围变化（F1，旧逻辑会误拒绝）。"""

    @classmethod
    def setUpClass(cls):
        try:
            import search_dialog
        except Exception as exc:
            raise unittest.SkipTest(f"无法导入 search_dialog：{exc}")
        cls.search_dialog = search_dialog

    def setUp(self):
        self.root = tempfile.mkdtemp(prefix="search_case_")
        _write(os.path.join(self.root, "CS101", "hw.txt"), "hw")

    def tearDown(self):
        shutil.rmtree(self.root, ignore_errors=True)

    def test_mixed_case_folder_is_not_a_change(self):
        snapshot = scanner.scope_snapshot(scanner.scan_directory(self.root))
        plan = _plan(self.root, [os.path.join("CS101", "hw.txt")])
        win = types.SimpleNamespace(
            _pending_plan=plan, _pending_root=self.root,
            _pending_scope_dirs=scanner.plan_scope_keys(plan)[1])
        result = self.search_dialog.SearchDialog._pending_scope_changes(
            win, snapshot, scanner.scope_diff, scanner.rescan_snapshot_detail,
            scanner.scope_in_dirs, scanner.plan_scope_keys, scanner.change_affects_plan,
            scanner.scope_key)
        self.assertEqual(result, ([], [], []))


class ExecuteWorkerScopeTest(unittest.TestCase):
    """执行线程里范围核对的三种结局：拒绝、核对出错、核对后取消。"""

    @classmethod
    def setUpClass(cls):
        try:
            import main
        except Exception as exc:
            raise unittest.SkipTest(f"无法导入 main：{exc}")
        cls.main = main

    def setUp(self):
        self.root = tempfile.mkdtemp(prefix="exec_scope_")

    def tearDown(self):
        shutil.rmtree(self.root, ignore_errors=True)

    def _worker(self, check):
        worker = self.main.ExecuteWorker(_plan(self.root, []), self.root, scope_check=check)
        seen = {"ok": [], "failed": [], "cancelled": [], "unverified": [], "changed": []}
        worker.finished_ok.connect(lambda r: seen["ok"].append(r))
        worker.failed.connect(lambda m: seen["failed"].append(m))
        worker.scope_cancelled.connect(lambda: seen["cancelled"].append(True))
        worker.scope_unverified.connect(lambda m: seen["unverified"].append(m))
        worker.scope_changed.connect(lambda m: seen["changed"].append(m))
        return worker, seen

    def test_unverified_status_moves_nothing(self):
        worker, seen = self._worker(lambda cancel, progress=None: ("unverified", "读取失败：测试"))
        worker.run()
        self.assertEqual(seen["unverified"], ["读取失败：测试"])
        self.assertEqual(seen["changed"], [])
        self.assertEqual(seen["ok"], [])
        self.assertEqual(seen["failed"], [])

    def test_check_exception_is_unverified_not_failed(self):
        def boom(cancel, progress=None):
            raise OSError("拒绝访问")
        worker, seen = self._worker(boom)
        worker.run()
        self.assertEqual(len(seen["unverified"]), 1)
        self.assertIn("拒绝访问", seen["unverified"][0])
        self.assertEqual(seen["failed"], [])
        self.assertEqual(seen["changed"], [])

    def test_cancel_after_check_moves_nothing(self):
        holder = {}

        def check(cancel, progress=None):
            holder["worker"].request_cancel()
            return ("ok", "")
        worker, seen = self._worker(check)
        holder["worker"] = worker
        worker.run()
        self.assertEqual(len(seen["cancelled"]), 1)
        self.assertEqual(seen["ok"], [])
        self.assertEqual(seen["failed"], [])


if __name__ == "__main__":
    unittest.main()
