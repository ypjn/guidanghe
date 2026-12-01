"""扫描不删文件、整包撤销、分类失败和搜索候选四条链路的组合回归。"""
from __future__ import annotations

import json
import os
import shutil
import sys
import tempfile
import time
import unittest

SRC = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if SRC not in sys.path:
    sys.path.insert(0, SRC)

from ai_fallback import AiStop  # noqa: E402
from executor import execute_plan, undo_latest_batch  # noqa: E402
from handbook_apply import apply_handbook_pack  # noqa: E402
from planner import (  # noqa: E402
    MODE_BY_DIRECTION_SEMESTER, OrganizePlan, PlanItem, generate_plan,
)
from scanner import FileEntry, scan_directory  # noqa: E402
from storage import Storage  # noqa: E402


def _item(root: str, rel: str) -> PlanItem:
    name = os.path.basename(rel)
    entry = FileEntry(
        abs_path=os.path.join(root, rel),
        rel_path=rel,
        filename=name,
        file_type="文档",
        size=12,
        size_display="12 B",
    )
    return PlanItem(
        file=entry,
        course="高等数学",
        file_type="文档",
        rule_applied="学期目录",
        target_dir_rel=os.path.join("_已整理", "课程", "高等数学"),
        target_filename=name,
        target_rel_path=os.path.join("_已整理", "课程", "高等数学", name),
        direction="课程",
        category="高等数学",
        rule_key="semester_dir:高等数学",
        selected=True,
    )


class _Ready:
    enabled = True

    def ready(self) -> bool:
        return True


def _invoice(evidence: str) -> str:
    return json.dumps({
        "category": "发票",
        "person": "",
        "action": "move",
        "evidence": evidence,
    }, ensure_ascii=False)


class ScanDoesNotDeleteTests(unittest.TestCase):
    def test_user_file_containing_archivetmp_stays_and_is_planned(self) -> None:
        root = tempfile.mkdtemp(prefix="archivebox_scan_keep_")
        self.addCleanup(shutil.rmtree, root, True)
        user = os.path.join(root, "notes.archivetmp.backup")
        payload = b"keep-these-bytes"
        with open(user, "wb") as handle:
            handle.write(payload)
        legacy = os.path.join(root, "left.archivetmp")
        with open(legacy, "wb") as handle:
            handle.write(b"legacy-temp")
        live = os.path.join(root, ".abtmp")
        with open(live, "wb") as handle:
            handle.write(b"live-temp")
        old = time.time() - 3 * 86400
        for path in (user, legacy, live):
            os.utime(path, (old, old))

        result = scan_directory(root, detect_project_roots=False)
        names = {entry.filename for entry in result.files}

        self.assertIn("notes.archivetmp.backup", names)
        self.assertNotIn("left.archivetmp", names)
        self.assertNotIn(".abtmp", names)
        with open(user, "rb") as handle:
            self.assertEqual(handle.read(), payload)
        with open(legacy, "rb") as handle:
            self.assertEqual(handle.read(), b"legacy-temp")
        with open(live, "rb") as handle:
            self.assertEqual(handle.read(), b"live-temp")


class PackageUndoTests(unittest.TestCase):
    def _project(self) -> tuple[str, str]:
        root = tempfile.mkdtemp(prefix="archivebox_pkg_undo_")
        self.addCleanup(shutil.rmtree, root, True)
        project = os.path.join(root, "mathorcup")
        os.makedirs(os.path.join(project, ".git"))
        with open(os.path.join(project, "main.py"), "w", encoding="utf-8") as handle:
            handle.write("print(1)\n")
        with open(os.path.join(root, "散页.txt"), "w", encoding="utf-8") as handle:
            handle.write("note\n")
        return root, project

    def test_handbook_can_rewrite_rule_key_and_undo_still_moves_the_folder(self) -> None:
        root, project = self._project()
        plan = generate_plan(
            scan_directory(root), MODE_BY_DIRECTION_SEMESTER, [])

        def ask(_settings, _messages):
            return _invoice("测试把整包也送进手册")

        apply_handbook_pack(plan, "财务", _Ready(), transport=ask)
        package = next(item for item in plan.items if item.is_package)
        self.assertEqual(package.action_kind, "package")
        self.assertEqual(package.rule_key, "package")
        self.assertFalse(package.selected)
        package.rule_key = "handbook"
        package.selected = True
        for item in plan.items:
            if item is not package:
                item.selected = False

        storage = Storage(root)
        self.addCleanup(storage.close)
        executed = execute_plan(plan, storage)
        self.assertEqual(executed.moved, 1, executed.errors)
        action = storage.get_actions(executed.batch_id)[0]
        self.assertEqual(action.action_kind, "package")
        self.assertEqual(action.rule_key, "handbook")
        moved = os.path.join(root, package.target_rel_path)
        self.assertTrue(os.path.isfile(os.path.join(moved, "main.py")))
        self.assertFalse(os.path.exists(project))

        undone = undo_latest_batch(storage)
        self.assertEqual(undone.restored, 1, undone.errors_list)
        self.assertTrue(os.path.isfile(os.path.join(project, "main.py")))
        self.assertFalse(os.path.exists(moved))

    def test_old_history_without_action_kind_still_uses_package_rule(self) -> None:
        root, project = self._project()
        plan = generate_plan(
            scan_directory(root), MODE_BY_DIRECTION_SEMESTER, [])
        for item in plan.items:
            item.selected = item.is_package
        storage = Storage(root)
        self.addCleanup(storage.close)
        executed = execute_plan(plan, storage)
        self.assertEqual(executed.moved, 1, executed.errors)
        storage.conn.execute("UPDATE actions SET action_kind = ''")
        storage.conn.commit()
        action = storage.get_actions(executed.batch_id)[0]
        self.assertEqual(action.action_kind, "")
        self.assertEqual(action.rule_key, "package")

        undone = undo_latest_batch(storage)
        self.assertEqual(undone.restored, 1, undone.errors_list)
        self.assertTrue(os.path.isfile(os.path.join(project, "main.py")))

    def test_handbook_rule_on_a_normal_file_undoes_as_a_file(self) -> None:
        root = tempfile.mkdtemp(prefix="archivebox_file_undo_")
        self.addCleanup(shutil.rmtree, root, True)
        with open(os.path.join(root, "note.txt"), "w", encoding="utf-8") as handle:
            handle.write("hello\n")
        plan = generate_plan(
            scan_directory(root, detect_project_roots=False),
            MODE_BY_DIRECTION_SEMESTER, [])
        item = next(entry for entry in plan.items if entry.file.filename == "note.txt")
        item.selected = True
        item.rule_key = "handbook"
        item.is_package = False
        storage = Storage(root)
        self.addCleanup(storage.close)
        executed = execute_plan(plan, storage)
        self.assertEqual(executed.moved, 1, executed.errors)
        action = storage.get_actions(executed.batch_id)[0]
        self.assertEqual(action.action_kind, "file")
        undone = undo_latest_batch(storage)
        self.assertEqual(undone.restored, 1, undone.errors_list)
        self.assertTrue(os.path.isfile(os.path.join(root, "note.txt")))


class ProtectVersusPackageTests(unittest.TestCase):
    def test_manual_protection_stays_put_even_if_checked(self) -> None:
        root = tempfile.mkdtemp(prefix="archivebox_keep_")
        self.addCleanup(shutil.rmtree, root, True)
        private = os.path.join(root, "私有资料")
        os.makedirs(private)
        with open(os.path.join(private, "secret.txt"), "w", encoding="utf-8") as handle:
            handle.write("secret\n")
        with open(os.path.join(root, "散页.txt"), "w", encoding="utf-8") as handle:
            handle.write("note\n")
        scan = scan_directory(
            root,
            protect_dirs=[(private, "manual", "用户手动保护")],
            detect_project_roots=False,
        )
        plan = generate_plan(scan, MODE_BY_DIRECTION_SEMESTER, [])
        kept = next(item for item in plan.items if item.file.filename == "私有资料")
        self.assertEqual(kept.action_kind, "keep")
        self.assertFalse(kept.is_package)
        self.assertFalse(kept.selected)
        self.assertEqual(kept.file.rel_path, kept.target_rel_path)
        self.assertNotIn("secret.txt", [item.file.rel_path for item in plan.items])
        kept.selected = True
        for item in plan.items:
            if item is not kept:
                item.selected = False
        storage = Storage(root)
        self.addCleanup(storage.close)
        executed = execute_plan(plan, storage)
        self.assertEqual(executed.moved, 0, executed.errors)
        self.assertTrue(os.path.isfile(os.path.join(private, "secret.txt")))
        action = storage.get_actions(executed.batch_id)[0]
        self.assertEqual(action.action_kind, "keep")
        self.assertEqual(action.status, "skipped")

    def test_auto_project_is_an_unchecked_package_until_chosen(self) -> None:
        root = tempfile.mkdtemp(prefix="archivebox_auto_pkg_")
        self.addCleanup(shutil.rmtree, root, True)
        project = os.path.join(root, "mathorcup")
        os.makedirs(os.path.join(project, ".git"))
        with open(os.path.join(project, "main.py"), "w", encoding="utf-8") as handle:
            handle.write("print(1)\n")
        plan = generate_plan(
            scan_directory(root), MODE_BY_DIRECTION_SEMESTER, [])
        package = next(item for item in plan.items if item.file.filename == "mathorcup")
        self.assertEqual(package.action_kind, "package")
        self.assertTrue(package.is_package)
        self.assertFalse(package.selected)
        self.assertIn("项目", package.target_rel_path.replace("\\", "/"))

    def test_manual_folder_inside_a_project_blocks_the_package_move(self) -> None:
        root = tempfile.mkdtemp(prefix="archivebox_nested_keep_")
        self.addCleanup(shutil.rmtree, root, True)
        project = os.path.join(root, "mathorcup")
        private = os.path.join(project, "私有")
        os.makedirs(os.path.join(project, ".git"))
        os.makedirs(private)
        with open(os.path.join(project, "main.py"), "w", encoding="utf-8") as handle:
            handle.write("print(1)\n")
        with open(os.path.join(private, "secret.txt"), "w", encoding="utf-8") as handle:
            handle.write("secret\n")
        plan = generate_plan(
            scan_directory(root, protect_dirs=[(private, "manual", "用户手动保护")]),
            MODE_BY_DIRECTION_SEMESTER, [])
        names = {item.file.filename: item for item in plan.items}
        self.assertNotIn("mathorcup", names)
        self.assertEqual(names["私有"].action_kind, "keep")
        self.assertFalse(names["私有"].selected)
        self.assertTrue(os.path.isfile(os.path.join(project, "main.py")))

    def test_handbook_does_not_retarget_keep_or_package(self) -> None:
        root = tempfile.mkdtemp(prefix="archivebox_frozen_")
        self.addCleanup(shutil.rmtree, root, True)
        private = os.path.join(root, "私有资料")
        os.makedirs(private)
        with open(os.path.join(private, "secret.txt"), "w", encoding="utf-8") as handle:
            handle.write("secret\n")
        project = os.path.join(root, "mathorcup")
        os.makedirs(os.path.join(project, ".git"))
        with open(os.path.join(project, "main.py"), "w", encoding="utf-8") as handle:
            handle.write("print(1)\n")
        plan = generate_plan(
            scan_directory(root, protect_dirs=[(private, "manual", "用户手动保护")]),
            MODE_BY_DIRECTION_SEMESTER, [])

        def ask(_settings, _messages):
            return _invoice("文件名写明是发票")

        apply_handbook_pack(plan, "财务", _Ready(), transport=ask)
        by_name = {item.file.filename: item for item in plan.items}
        self.assertEqual(by_name["私有资料"].action_kind, "keep")
        self.assertEqual(by_name["私有资料"].rule_key, "protect:manual")
        self.assertFalse(by_name["私有资料"].selected)
        self.assertEqual(by_name["mathorcup"].action_kind, "package")
        self.assertEqual(by_name["mathorcup"].rule_key, "package")
        self.assertFalse(by_name["mathorcup"].selected)


class HandbookFailureTests(unittest.TestCase):
    def test_session_open_failure_does_not_keep_course_selection(self) -> None:
        root = tempfile.mkdtemp(prefix="archivebox_pack_open_")
        self.addCleanup(shutil.rmtree, root, True)
        session = os.path.join(root, ".organizer", "handbook", "财务.json")
        os.makedirs(os.path.dirname(session))
        with open(session, "w", encoding="utf-8") as handle:
            handle.write("{")
        course = _item(root, "高等数学 作业.pdf")
        chosen = _item(root, "手动保留.pdf")
        chosen.is_manual_overridden = True
        chosen.target_dir_rel = os.path.join("_已整理", "课程", "手动")
        chosen.target_rel_path = os.path.join(
            chosen.target_dir_rel, chosen.file.filename)
        plan = OrganizePlan(
            root=root, mode=MODE_BY_DIRECTION_SEMESTER, rules=[],
            items=[course, chosen])

        def boom(_settings, _messages):
            raise AssertionError("会话打不开时不应再问模型")

        note = apply_handbook_pack(plan, "财务", _Ready(), transport=boom)
        self.assertIn("没有用上", note)
        self.assertFalse(course.selected)
        self.assertFalse(course.target_rel_path.replace("\\", "/").startswith(
            "_已整理/课程"))
        self.assertIn("保持原位", course.rule_applied)
        self.assertTrue(chosen.selected)
        self.assertTrue(chosen.target_rel_path.replace("\\", "/").startswith(
            "_已整理/课程/手动"))

    def test_ai_stop_holds_every_file_not_yet_classified(self) -> None:
        root = tempfile.mkdtemp(prefix="archivebox_pack_stop_")
        self.addCleanup(shutil.rmtree, root, True)
        first = _item(root, "2026-03-14 京东 发票.pdf")
        second = _item(root, "合同.pdf")
        third = _item(root, "另一份.pdf")
        plan = OrganizePlan(
            root=root, mode=MODE_BY_DIRECTION_SEMESTER, rules=[],
            items=[first, second, third])
        calls = []

        def ask(_settings, _messages):
            calls.append(1)
            if len(calls) == 1:
                return _invoice("文件名写明是发票")
            raise AiStop("接口超时")

        note = apply_handbook_pack(plan, "财务", _Ready(), transport=ask)
        self.assertEqual(len(calls), 2)
        self.assertIn("接口超时", note)
        self.assertTrue(first.selected)
        self.assertIn("发票", first.target_rel_path.replace("\\", "/"))
        for item in (second, third):
            self.assertFalse(item.selected)
            self.assertFalse(item.target_rel_path.replace("\\", "/").startswith(
                "_已整理/课程"))
            self.assertIn("接口超时", item.rule_applied)
            self.assertIn("保持原位", item.rule_applied)


class LookupBeyondPageTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.mkdtemp(prefix="archivebox_lookup_")
        self.addCleanup(shutil.rmtree, self.tmp, True)

    def _store(self, label: str):
        from index_service import update_space
        from index_store import IndexStore, SpaceSpec

        root = os.path.join(self.tmp, label)
        os.makedirs(root)
        store = IndexStore(os.path.join(self.tmp, label + ".db"))
        self.addCleanup(store.close)
        spec = SpaceSpec("sp-" + label, root, label, {})
        store.upsert_space(spec, "2026-11-22T00:00:00")
        return root, store, spec, update_space

    def test_pages_after_two_hundred_stay_reachable(self) -> None:
        from content_search import search_files
        from index_store import SearchQuery
        from search_intent import understand
        from search_session import run_lookup

        root, store, spec, update_space = self._store("wide")
        for number in range(250):
            path = os.path.join(root, f"marker_{number:04d}.bin")
            with open(path, "wb") as handle:
                handle.write(b"neutral")
        update_space(spec.space_id, store=store, read_content=False)

        direct = search_files(store, SearchQuery(text="marker", limit=500))
        self.assertEqual(len(direct.hits), 250)
        self.assertFalse(direct.truncated_scan)

        pages = [
            run_lookup(store, understand("marker"), limit=50, offset=offset)
            for offset in (0, 50, 100, 150, 200, 250)
        ]
        self.assertEqual([len(page.hits) for page in pages], [50, 50, 50, 50, 50, 0])
        seen = [hit.file_id for page in pages for hit in page.hits]
        self.assertEqual(len(seen), 250)
        self.assertEqual(len(set(seen)), 250)
        self.assertFalse(pages[0].truncated_query)
        self.assertNotIn("候选超过", pages[0].note)

    def test_intersection_finds_a_match_past_the_old_two_hundred_cap(self) -> None:
        from search_intent import understand
        from search_session import run_lookup

        root, store, spec, update_space = self._store("cross")
        for number in range(220):
            path = os.path.join(root, f"alpha_{number:04d}.txt")
            with open(path, "w", encoding="utf-8") as handle:
                handle.write("neutral\n")
        update_space(spec.space_id, store=store, read_content=False)
        target = max(store.present_files(), key=lambda item: item.file_id)
        with open(os.path.join(root, target.rel_path), "w", encoding="utf-8") as handle:
            handle.write("beta\n")
        update_space(spec.space_id, store=store, read_content=True)

        page = run_lookup(store, understand("alpha beta"), limit=50)
        self.assertEqual({hit.file_id for hit in page.hits}, {target.file_id})
        self.assertFalse(page.truncated_query)


if __name__ == "__main__":
    unittest.main()
