"""撤销时的目录归属：用户原来的目录必须留下。

这次整理新建的空目录，在删除没法对应到具体文件夹时也先保留。

这些用例用合成样本。每个场景单独成测试，避免前一个断言失败后
后面的风险完全没被跑到。文件必须先真实整理走，再撤销回来，并用
SHA-256 核对内容；不能因为原路径上还有一份从未移动过的文件就算通过。
"""

from __future__ import annotations

import hashlib
import os
import shutil
import sqlite3
import sys
import tempfile
import unittest
from unittest.mock import patch

SRC = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if SRC not in sys.path:
    sys.path.insert(0, SRC)

import executor
from executor import execute_plan, recover_batch, undo_latest_batch
from planner import OrganizePlan, PlanItem
from scanner import FileEntry
from storage import Storage

try:
    from tests._paths import make_dir_link
except ImportError:
    from _paths import make_dir_link


def sha256_path(path: str) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()


def write_bytes(path: str, body: bytes) -> str:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as handle:
        handle.write(body)
    return hashlib.sha256(body).hexdigest()


def build_item(root: str, src_rel: str, target_rel: str, body: bytes,
               selected: bool = True) -> PlanItem:
    src_abs = os.path.join(root, src_rel)
    write_bytes(src_abs, body)
    entry = FileEntry(
        abs_path=src_abs,
        rel_path=src_rel,
        filename=os.path.basename(src_rel),
        file_type="文档",
        size=len(body),
        size_display=f"{len(body)} B",
    )
    return PlanItem(
        file=entry,
        course="高等数学",
        file_type="文档",
        rule_applied="目录归属测试",
        target_dir_rel=os.path.dirname(target_rel),
        target_filename=os.path.basename(target_rel),
        target_rel_path=target_rel,
        source_sha256=hashlib.sha256(body).hexdigest(),
        selected=selected,
        rule_key="test:dir-ownership",
    )


def make_plan(root: str, items, target_root: str = "") -> OrganizePlan:
    return OrganizePlan(
        root=root,
        mode="by_type",
        rules=[],
        items=list(items),
        target_root=target_root or "",
    )


def created_columns(storage: Storage) -> set:
    return {row[1] for row in storage.conn.execute(
        "PRAGMA table_info(created_dirs)")}


def created_rows(storage: Storage):
    columns = created_columns(storage)
    wanted = ["rel_path"]
    for name in ("dev", "ino", "birth_ns", "volume_id", "purpose"):
        if name in columns:
            wanted.append(name)
    sql = "SELECT " + ", ".join(wanted) + " FROM created_dirs ORDER BY id ASC"
    rows = []
    for raw in storage.conn.execute(sql):
        item = {"rel_path": raw[0]}
        for index, name in enumerate(wanted[1:], start=1):
            item[name] = raw[index]
        rows.append(item)
    return rows


class UndoDirOwnershipTests(unittest.TestCase):
    def setUp(self):
        self.base = tempfile.mkdtemp(prefix="ab_own_")
        self.root = os.path.join(self.base, "资料")
        self.outside = os.path.join(self.base, "范围外")
        os.makedirs(self.root)
        os.makedirs(self.outside)
        self.sentinel_body = "范围外哨兵-不要动".encode("utf-8")
        self.sentinel = os.path.join(self.outside, "哨兵.txt")
        self.sentinel_sha = write_bytes(self.sentinel, self.sentinel_body)
        self.storage = None

    def tearDown(self):
        if self.storage is not None:
            try:
                self.storage.close()
            except Exception:
                pass
            self.storage = None
        shutil.rmtree(self.base, ignore_errors=True)

    def open_storage(self, root=None) -> Storage:
        if self.storage is not None:
            self.storage.close()
        self.storage = Storage(root or self.root)
        return self.storage

    def plant_untouched(self, root=None) -> tuple:
        root = root or self.root
        path = os.path.join(root, "不要整理.txt")
        digest = write_bytes(path, "没有被选中的原文件".encode("utf-8"))
        return path, digest

    def assert_guards(self, untouched=()):
        self.assertEqual(sha256_path(self.sentinel), self.sentinel_sha)
        self.assertTrue(os.path.isfile(self.sentinel))
        for path, digest in untouched:
            self.assertTrue(os.path.isfile(path), path)
            self.assertEqual(sha256_path(path), digest)

    def assert_roundtrip_moved(self, src: str, dst: str, digest: str):
        """整理后原处必须消失、目标哈希必须一致，否则后面的撤销断言无效。"""
        self.assertFalse(
            os.path.exists(src),
            "整理后原文件还在，不能把「文件从没移动」当成撤销成功")
        self.assertTrue(os.path.isfile(dst), dst)
        self.assertEqual(sha256_path(dst), digest)

    def assert_restored(self, src: str, dst: str, digest: str):
        self.assertTrue(os.path.isfile(src), src)
        self.assertEqual(sha256_path(src), digest)
        self.assertFalse(os.path.exists(dst), dst)

    def test_01_preexisting_empty_parent_survives_undo(self):
        course = os.path.join(self.root, "课程")
        os.makedirs(course)
        body = "高数笔记-原有空父目录".encode("utf-8")
        digest = hashlib.sha256(body).hexdigest()
        item = build_item(self.root, "笔记.txt", os.path.join("课程", "高等数学", "笔记.txt"), body)
        untouched = self.plant_untouched()
        storage = self.open_storage()
        result = execute_plan(make_plan(self.root, [item]), storage)
        self.assertEqual(result.moved, 1, result.errors)
        src = os.path.join(self.root, "笔记.txt")
        dst = os.path.join(self.root, "课程", "高等数学", "笔记.txt")
        self.assert_roundtrip_moved(src, dst, digest)
        undo = undo_latest_batch(storage)
        self.assert_restored(src, dst, digest)
        self.assert_guards([untouched])
        created = os.path.join(course, "高等数学")
        with self.subTest("用户原有空目录"):
            self.assertTrue(
                os.path.isdir(course),
                f"撤销显示完整成功={undo.is_complete}，恢复 {undo.restored} 项，"
                f"但原来就有的空文件夹「课程」不见了")
        with self.subTest("本次新建目录先保留"):
            self.assertTrue(os.path.isdir(created), created)
            self.assertIn("删除没法准确对应到这个文件夹，所以先保留",
                          "\n".join(undo.notes))
        with self.subTest("保留不是报错"):
            self.assertEqual(undo.errors, 0, undo.errors_list)
            self.assertTrue(undo.is_complete, undo.summary())
            text = "\n".join(undo.notes)
            self.assertIn("原来就有", text)
            self.assertIn("课程", text)
            self.assertIn("已保留", text)
            self.assertFalse(any("原来就有" in line for line in undo.errors_list))

    def test_02_created_multilevel_dirs_are_kept_when_delete_cannot_be_bound(self):
        body = "多级新建目录".encode("utf-8")
        digest = hashlib.sha256(body).hexdigest()
        rel = os.path.join("课程", "高等数学", "章节", "笔记.txt")
        item = build_item(self.root, "笔记.txt", rel, body)
        untouched = self.plant_untouched()
        storage = self.open_storage()
        result = execute_plan(make_plan(self.root, [item]), storage)
        self.assertEqual(result.moved, 1, result.errors)
        src = os.path.join(self.root, "笔记.txt")
        dst = os.path.join(self.root, rel)
        self.assert_roundtrip_moved(src, dst, digest)
        self.assertTrue(os.path.isdir(os.path.join(self.root, "课程", "高等数学", "章节")))
        undo = undo_latest_batch(storage)
        self.assert_restored(src, dst, digest)
        self.assert_guards([untouched])
        self.assertTrue(os.path.isdir(os.path.join(self.root, "课程", "高等数学", "章节")))
        self.assertIn("删除没法准确对应到这个文件夹，所以先保留", "\n".join(undo.notes))
        self.assertEqual(undo.errors, 0, undo.errors_list)
        self.assertTrue(undo.is_complete, undo.summary())

    def test_02b_created_dirs_store_device_and_inode(self):
        body = "身份记录".encode("utf-8")
        rel = os.path.join("课程", "高等数学", "笔记.txt")
        item = build_item(self.root, "笔记.txt", rel, body)
        storage = self.open_storage()
        result = execute_plan(make_plan(self.root, [item]), storage)
        self.assertEqual(result.moved, 1, result.errors)
        dst = os.path.join(self.root, rel)
        self.assertTrue(os.path.isfile(dst))
        columns = created_columns(storage)
        self.assertIn("dev", columns)
        self.assertIn("ino", columns)
        self.assertIn("purpose", columns)
        rows = [row for row in created_rows(storage)
                if row.get("purpose") == "organize"]
        self.assertGreaterEqual(len(rows), 2)
        live = os.lstat(os.path.join(self.root, "课程", "高等数学"))
        matched = [
            row for row in rows
            if os.path.normpath(row["rel_path"]) == os.path.normpath(
                os.path.join("课程", "高等数学"))
        ]
        self.assertEqual(len(matched), 1, rows)
        self.assertEqual(int(matched[0]["dev"]), int(live.st_dev))
        self.assertEqual(int(matched[0]["ino"]), int(live.st_ino))
        organize_rels = [os.path.normpath(row["rel_path"]) for row in rows]
        self.assertIn(os.path.normpath(os.path.join("课程", "高等数学")), organize_rels)
        self.assertIn(os.path.normpath("课程"), organize_rels)

    def test_03_mix_of_preexisting_and_created_dirs(self):
        course = os.path.join(self.root, "课程")
        os.makedirs(course)
        body = "混合目录".encode("utf-8")
        digest = hashlib.sha256(body).hexdigest()
        rel = os.path.join("课程", "高等数学", "章节", "笔记.txt")
        item = build_item(self.root, "笔记.txt", rel, body)
        untouched = self.plant_untouched()
        storage = self.open_storage()
        execute_plan(make_plan(self.root, [item]), storage)
        src = os.path.join(self.root, "笔记.txt")
        dst = os.path.join(self.root, rel)
        self.assert_roundtrip_moved(src, dst, digest)
        undo = undo_latest_batch(storage)
        self.assert_restored(src, dst, digest)
        self.assert_guards([untouched])
        with self.subTest("原有课程还在"):
            self.assertTrue(os.path.isdir(course))
        with self.subTest("新建的深层目录先保留"):
            self.assertTrue(os.path.isdir(os.path.join(course, "高等数学")))
            self.assertIn("所以先保留", "\n".join(undo.notes))
        with self.subTest("说明"):
            text = "\n".join(undo.notes)
            self.assertIn("原来就有", text)
            self.assertEqual(undo.errors, 0, undo.errors_list)

    def test_04_directory_created_by_someone_else_is_not_ours(self):
        course = os.path.join(self.root, "课程")
        os.makedirs(course)
        body = "抢先创建".encode("utf-8")
        digest = hashlib.sha256(body).hexdigest()
        rel = os.path.join("课程", "高等数学", "笔记.txt")
        item = build_item(self.root, "笔记.txt", rel, body)
        untouched = self.plant_untouched()
        storage = self.open_storage()
        real_mkdir = executor.os.mkdir
        real_makedirs = executor.os.makedirs

        def race_mkdir(path, *args, **kwargs):
            if os.path.basename(os.path.abspath(path)) == "高等数学":
                if not os.path.exists(path):
                    real_mkdir(path, *args, **kwargs)
                raise FileExistsError(path)
            return real_mkdir(path, *args, **kwargs)

        def race_makedirs(path, *args, **kwargs):
            if (os.path.basename(os.path.abspath(path)) == "高等数学"
                    and not os.path.isdir(path)):
                real_mkdir(path)
            return real_makedirs(path, *args, **kwargs)

        executor.os.mkdir = race_mkdir
        executor.os.makedirs = race_makedirs
        try:
            result = execute_plan(make_plan(self.root, [item]), storage)
        finally:
            executor.os.mkdir = real_mkdir
            executor.os.makedirs = real_makedirs
        self.assertEqual(result.moved, 1, result.errors)
        src = os.path.join(self.root, "笔记.txt")
        dst = os.path.join(self.root, rel)
        self.assert_roundtrip_moved(src, dst, digest)
        raced = os.path.join(course, "高等数学")
        raced_ino = os.lstat(raced).st_ino
        undo = undo_latest_batch(storage)
        self.assert_restored(src, dst, digest)
        self.assert_guards([untouched])
        with self.subTest("原有课程"):
            self.assertTrue(os.path.isdir(course))
        with self.subTest("抢先创建的目录还在且是同一个"):
            self.assertTrue(os.path.isdir(raced))
            self.assertEqual(os.lstat(raced).st_ino, raced_ino)
        with self.subTest("没有把它登记成可清理目录"):
            self.assertIn("purpose", created_columns(storage))
            owned = [
                os.path.normpath(row["rel_path"])
                for row in created_rows(storage)
                if row.get("purpose") == "organize"
            ]
            self.assertNotIn(os.path.normpath(os.path.join("课程", "高等数学")), owned)
        self.assertEqual(undo.errors, 0, undo.errors_list)

    def test_05_recreated_same_path_is_not_the_same_directory(self):
        body = "目录被重建".encode("utf-8")
        digest = hashlib.sha256(body).hexdigest()
        rel = os.path.join("高等数学", "笔记.txt")
        item = build_item(self.root, "笔记.txt", rel, body)
        untouched = self.plant_untouched()
        storage = self.open_storage()
        execute_plan(make_plan(self.root, [item]), storage)
        src = os.path.join(self.root, "笔记.txt")
        dst = os.path.join(self.root, rel)
        self.assert_roundtrip_moved(src, dst, digest)
        created = os.path.join(self.root, "高等数学")
        holder = os.path.join(self.root, "_临时夹")
        os.mkdir(holder)
        os.rename(dst, os.path.join(holder, "笔记.txt"))
        os.rmdir(created)
        os.mkdir(created)
        new_ino = os.lstat(created).st_ino
        os.rename(os.path.join(holder, "笔记.txt"), dst)
        os.rmdir(holder)
        self.assertEqual(sha256_path(dst), digest)
        undo = undo_latest_batch(storage)
        self.assert_restored(src, dst, digest)
        self.assert_guards([untouched])
        with self.subTest("重建后的目录还在"):
            self.assertTrue(os.path.isdir(created))
            self.assertEqual(os.lstat(created).st_ino, new_ino)
        with self.subTest("说明是跳过清理而不是失败"):
            text = "\n".join(undo.notes)
            self.assertIn("不是整理时创建的那个", text)
            self.assertIn("已跳过清理", text)
            self.assertEqual(undo.errors, 0, undo.errors_list)
            self.assertTrue(undo.is_complete, undo.summary())

    def test_06_new_file_in_target_dir_is_kept(self):
        body = "原笔记".encode("utf-8")
        digest = hashlib.sha256(body).hexdigest()
        rel = os.path.join("课程", "高等数学", "笔记.txt")
        item = build_item(self.root, "笔记.txt", rel, body)
        untouched = self.plant_untouched()
        storage = self.open_storage()
        execute_plan(make_plan(self.root, [item]), storage)
        src = os.path.join(self.root, "笔记.txt")
        dst = os.path.join(self.root, rel)
        self.assert_roundtrip_moved(src, dst, digest)
        added = os.path.join(self.root, "课程", "高等数学", "用户新资料.txt")
        added_sha = write_bytes(added, "整理之后放进去的资料".encode("utf-8"))
        undo = undo_latest_batch(storage)
        self.assert_restored(src, dst, digest)
        self.assertEqual(sha256_path(added), added_sha)
        self.assertTrue(os.path.isdir(os.path.join(self.root, "课程", "高等数学")))
        self.assert_guards([untouched])
        text = "\n".join(undo.notes)
        self.assertIn("其他内容", text)
        self.assertIn("已保留", text)
        self.assertEqual(undo.errors, 0, undo.errors_list)
        self.assertTrue(undo.is_complete, undo.summary())

    def test_07_hidden_file_in_target_dir_is_kept(self):
        body = "原笔记-隐藏".encode("utf-8")
        digest = hashlib.sha256(body).hexdigest()
        rel = os.path.join("课程", "高等数学", "笔记.txt")
        item = build_item(self.root, "笔记.txt", rel, body)
        untouched = self.plant_untouched()
        storage = self.open_storage()
        execute_plan(make_plan(self.root, [item]), storage)
        src = os.path.join(self.root, "笔记.txt")
        dst = os.path.join(self.root, rel)
        self.assert_roundtrip_moved(src, dst, digest)
        hidden = os.path.join(self.root, "课程", "高等数学", ".藏起来的笔记.txt")
        hidden_sha = write_bytes(hidden, "隐藏的新资料".encode("utf-8"))
        undo = undo_latest_batch(storage)
        self.assert_restored(src, dst, digest)
        self.assertEqual(sha256_path(hidden), hidden_sha)
        self.assertTrue(os.path.isdir(os.path.dirname(hidden)))
        self.assert_guards([untouched])
        text = "\n".join(undo.notes)
        self.assertIn("其他内容", text)
        self.assertIn("已保留", text)
        self.assertEqual(undo.errors, 0, undo.errors_list)

    def test_08_rebuilt_source_dir_is_not_registered_for_cleanup(self):
        body = "来源目录要重建".encode("utf-8")
        digest = hashlib.sha256(body).hexdigest()
        item = build_item(
            self.root, os.path.join("旧资料", "笔记.txt"),
            os.path.join("课程", "高等数学", "笔记.txt"), body)
        untouched = self.plant_untouched()
        storage = self.open_storage()
        execute_plan(make_plan(self.root, [item]), storage)
        src = os.path.join(self.root, "旧资料", "笔记.txt")
        dst = os.path.join(self.root, "课程", "高等数学", "笔记.txt")
        self.assert_roundtrip_moved(src, dst, digest)
        os.rmdir(os.path.join(self.root, "旧资料"))
        self.assertFalse(os.path.exists(os.path.join(self.root, "旧资料")))
        undo = undo_latest_batch(storage)
        self.assert_restored(src, dst, digest)
        self.assertTrue(os.path.isdir(os.path.join(self.root, "旧资料")))
        self.assert_guards([untouched])
        rels = [os.path.normpath(row["rel_path"]) for row in created_rows(storage)]
        self.assertNotIn(
            os.path.normpath("旧资料"), rels,
            "撤销时重建的来源目录被登记进了可清理目录")
        text = "\n".join(undo.notes)
        self.assertIn("重新建立", text)
        self.assertEqual(undo.errors, 0, undo.errors_list)

    def test_09_double_root_undo_does_not_delete_same_relative_path(self):
        source = os.path.join(self.base, "来源")
        target = os.path.join(self.base, "目标库")
        os.makedirs(source)
        os.makedirs(target)
        decoy = os.path.join(target, "旧资料")
        os.makedirs(decoy)
        decoy_ino = os.lstat(decoy).st_ino
        body = "双根来源重建".encode("utf-8")
        digest = hashlib.sha256(body).hexdigest()
        item = build_item(
            source, os.path.join("旧资料", "笔记.txt"),
            os.path.join("课程", "高等数学", "笔记.txt"), body)
        untouched = self.plant_untouched(source)
        storage = self.open_storage(source)
        result = execute_plan(make_plan(source, [item], target_root=target), storage)
        self.assertEqual(result.moved, 1, result.errors)
        src = os.path.join(source, "旧资料", "笔记.txt")
        dst = os.path.join(target, "课程", "高等数学", "笔记.txt")
        self.assert_roundtrip_moved(src, dst, digest)
        os.rmdir(os.path.join(source, "旧资料"))
        undo = undo_latest_batch(storage)
        self.assert_restored(src, dst, digest)
        self.assert_guards([untouched])
        with self.subTest("目标里同名的用户目录还在"):
            self.assertTrue(os.path.isdir(decoy))
            self.assertEqual(os.lstat(decoy).st_ino, decoy_ino)
            self.assertEqual(os.listdir(decoy), [])
        with self.subTest("来源目录已重建且文件回来了"):
            self.assertTrue(os.path.isdir(os.path.join(source, "旧资料")))
            self.assertEqual(sha256_path(src), digest)
        with self.subTest("本次在目标新建的目录先保留"):
            self.assertTrue(os.path.isdir(os.path.join(target, "课程")))
            self.assertIn("所以先保留", "\n".join(undo.notes))
        self.assertEqual(undo.errors, 0, undo.errors_list)
        rels = [os.path.normpath(row["rel_path"]) for row in created_rows(storage)
                if row.get("purpose", "organize") == "organize"
                or "purpose" not in row]
        # 旧实现没有 purpose，凡是登记进去的相对路径都会拿去清目标根。
        if "purpose" in created_columns(storage):
            rels = [os.path.normpath(row["rel_path"]) for row in created_rows(storage)
                    if row.get("purpose") == "organize"]
        self.assertNotIn(os.path.normpath("旧资料"), rels)

    def test_10_partial_undo_only_cleans_dirs_of_restored_files(self):
        course = os.path.join(self.root, "课程")
        os.makedirs(course)
        body_a = "能撤回去的".encode("utf-8")
        body_b = "撤不回去的".encode("utf-8")
        digest_a = hashlib.sha256(body_a).hexdigest()
        digest_b = hashlib.sha256(body_b).hexdigest()
        item_a = build_item(
            self.root, "甲.txt", os.path.join("课程", "高等数学", "甲.txt"), body_a)
        item_b = build_item(
            self.root, "乙.txt", os.path.join("其他", "线性代数", "乙.txt"), body_b)
        untouched = self.plant_untouched()
        storage = self.open_storage()
        result = execute_plan(make_plan(self.root, [item_a, item_b]), storage)
        self.assertEqual(result.moved, 2, result.errors)
        src_a = os.path.join(self.root, "甲.txt")
        dst_a = os.path.join(self.root, "课程", "高等数学", "甲.txt")
        src_b = os.path.join(self.root, "乙.txt")
        dst_b = os.path.join(self.root, "其他", "线性代数", "乙.txt")
        self.assert_roundtrip_moved(src_a, dst_a, digest_a)
        self.assert_roundtrip_moved(src_b, dst_b, digest_b)
        occupant = "原路径上后来出现的文件".encode("utf-8")
        occupant_sha = write_bytes(src_b, occupant)
        undo = undo_latest_batch(storage)
        self.assert_restored(src_a, dst_a, digest_a)
        self.assertEqual(sha256_path(dst_b), digest_b)
        self.assertFalse(os.path.exists(os.path.join(self.root, "乙.txt"))
                         and sha256_path(src_b) == digest_b)
        self.assertEqual(sha256_path(src_b), occupant_sha)
        self.assert_guards([untouched])
        with self.subTest("成功项的新建目录先保留"):
            self.assertTrue(os.path.isdir(os.path.join(course, "高等数学")))
            self.assertEqual(os.listdir(os.path.join(course, "高等数学")), [])
        with self.subTest("失败项的目录和文件还在"):
            self.assertTrue(os.path.isfile(dst_b))
            self.assertTrue(os.path.isdir(os.path.join(self.root, "其他", "线性代数")))
        with self.subTest("用户原有空父目录还在"):
            self.assertTrue(
                os.path.isdir(course),
                "只成功撤销了一部分，却把另一支原来就有的空文件夹删了")
        with self.subTest("批次没有被标成全部撤销"):
            self.assertFalse(undo.is_complete, undo.summary())
            self.assertIn("部分", undo.summary())
            batch = storage.get_batch(undo.batch_id)
            self.assertEqual(batch.status, "partial_failed_undone")
            self.assertEqual(undo.restored, 1)
            self.assertGreaterEqual(undo.conflict, 1)

    def test_11_partial_failure_can_be_retried(self):
        body_a = "第一次就能回去".encode("utf-8")
        body_b = "第二次才回去".encode("utf-8")
        digest_a = hashlib.sha256(body_a).hexdigest()
        digest_b = hashlib.sha256(body_b).hexdigest()
        item_a = build_item(self.root, "甲.txt", os.path.join("甲夹", "甲.txt"), body_a)
        item_b = build_item(self.root, "乙.txt", os.path.join("乙夹", "乙.txt"), body_b)
        untouched = self.plant_untouched()
        storage = self.open_storage()
        result = execute_plan(make_plan(self.root, [item_a, item_b]), storage)
        self.assertEqual(result.moved, 2, result.errors)
        src_a = os.path.join(self.root, "甲.txt")
        dst_a = os.path.join(self.root, "甲夹", "甲.txt")
        src_b = os.path.join(self.root, "乙.txt")
        dst_b = os.path.join(self.root, "乙夹", "乙.txt")
        self.assert_roundtrip_moved(src_a, dst_a, digest_a)
        self.assert_roundtrip_moved(src_b, dst_b, digest_b)
        occupant_sha = write_bytes(src_b, "暂时占着原路径".encode("utf-8"))
        first = undo_latest_batch(storage)
        self.assertEqual(sha256_path(src_a), digest_a)
        self.assertEqual(sha256_path(dst_b), digest_b)
        self.assertEqual(sha256_path(src_b), occupant_sha)
        self.assertEqual(storage.get_batch(first.batch_id).status,
                         "partial_failed_undone")
        self.assertFalse(first.is_complete)
        os.remove(src_b)
        second = undo_latest_batch(storage)
        self.assert_restored(src_b, dst_b, digest_b)
        self.assertEqual(sha256_path(src_a), digest_a)
        self.assertEqual(storage.get_batch(first.batch_id).status, "undone")
        self.assertTrue(second.is_complete, second.summary())
        self.assertTrue(os.path.isdir(os.path.join(self.root, "甲夹")))
        self.assertTrue(os.path.isdir(os.path.join(self.root, "乙夹")))
        self.assertEqual(os.listdir(os.path.join(self.root, "甲夹")), [])
        self.assertEqual(os.listdir(os.path.join(self.root, "乙夹")), [])
        self.assertIn("所以先保留", "\n".join(second.notes))
        self.assert_guards([untouched])

    def test_12_occupied_original_path_keeps_both_files(self):
        course = os.path.join(self.root, "课程")
        os.makedirs(course)
        body = "想撤回去但原路径被占了".encode("utf-8")
        digest = hashlib.sha256(body).hexdigest()
        rel = os.path.join("课程", "高等数学", "笔记.txt")
        item = build_item(self.root, "笔记.txt", rel, body)
        untouched = self.plant_untouched()
        storage = self.open_storage()
        execute_plan(make_plan(self.root, [item]), storage)
        src = os.path.join(self.root, "笔记.txt")
        dst = os.path.join(self.root, rel)
        self.assert_roundtrip_moved(src, dst, digest)
        occupant_sha = write_bytes(src, "这是后来放在原路径的另一份".encode("utf-8"))
        undo = undo_latest_batch(storage)
        self.assertEqual(sha256_path(dst), digest)
        self.assertEqual(sha256_path(src), occupant_sha)
        self.assertTrue(os.path.isdir(os.path.join(self.root, "课程", "高等数学")))
        self.assertTrue(os.path.isdir(course))
        self.assertFalse(undo.is_complete)
        self.assertTrue(any("原路径已被占用" in line
                            for line in undo.conflicts + undo.errors_list))
        self.assertEqual(storage.get_batch(undo.batch_id).status,
                         "partial_failed_undone")
        self.assert_guards([untouched])

    def test_13_legacy_rows_without_identity_are_not_deleted(self):
        body = "旧历史里的文件".encode("utf-8")
        digest = hashlib.sha256(body).hexdigest()
        target_rel = os.path.join("课程", "高等数学", "旧文件.txt")
        target = os.path.join(self.root, target_rel)
        write_bytes(target, body)
        self._write_legacy_batch(
            self.root,
            source_rel="旧文件.txt",
            target_rel=target_rel,
            body=body,
            created=["课程", os.path.join("课程", "高等数学")],
        )
        untouched = self.plant_untouched()
        storage = self.open_storage()
        self.assertEqual(sha256_path(target), digest)
        self.assertFalse(os.path.exists(os.path.join(self.root, "旧文件.txt")))
        undo = undo_latest_batch(storage)
        src = os.path.join(self.root, "旧文件.txt")
        self.assert_restored(src, target, digest)
        self.assert_guards([untouched])
        with self.subTest("没有身份信息就不删目录"):
            self.assertTrue(os.path.isdir(os.path.join(self.root, "课程", "高等数学")))
            self.assertTrue(os.path.isdir(os.path.join(self.root, "课程")))
        with self.subTest("说明是记录不足而不是操作失败"):
            text = "\n".join(undo.notes)
            self.assertIn("没有足够信息", text)
            self.assertEqual(undo.errors, 0, undo.errors_list)
            self.assertTrue(undo.is_complete, undo.summary())

    def test_14_symlink_hop_is_not_removed(self):
        body = "经过链接的目录".encode("utf-8")
        digest = hashlib.sha256(body).hexdigest()
        rel = os.path.join("课程", "高等数学", "笔记.txt")
        item = build_item(self.root, "笔记.txt", rel, body)
        untouched = self.plant_untouched()
        storage = self.open_storage()
        execute_plan(make_plan(self.root, [item]), storage)
        src = os.path.join(self.root, "笔记.txt")
        dst = os.path.join(self.root, rel)
        self.assert_roundtrip_moved(src, dst, digest)
        real_parent = os.path.join(self.root, "旁路")
        os.mkdir(real_parent)
        sentinel = os.path.join(real_parent, "哨兵.txt")
        sentinel_sha = write_bytes(sentinel, "链接旁边的哨兵".encode("utf-8"))
        os.rename(os.path.join(self.root, "课程", "高等数学"),
                  os.path.join(real_parent, "高等数学"))
        os.rmdir(os.path.join(self.root, "课程"))
        kind = make_dir_link(real_parent, os.path.join(self.root, "课程"))
        followed = os.path.join(self.root, rel)
        self.assertEqual(sha256_path(followed), digest)
        real_dir = os.path.join(real_parent, "高等数学")
        real_ino = os.lstat(real_dir).st_ino
        undo = undo_latest_batch(storage)
        self.assert_restored(src, os.path.join(real_parent, "高等数学", "笔记.txt"), digest)
        self.assert_guards([untouched])
        with self.subTest("没有顺着链接删掉真实目录"):
            self.assertTrue(os.path.isdir(real_dir))
            self.assertEqual(os.lstat(real_dir).st_ino, real_ino)
            self.assertFalse(os.path.exists(os.path.join(real_dir, "笔记.txt")))
        with self.subTest("哨兵还在"):
            self.assertEqual(sha256_path(sentinel), sentinel_sha)
        with self.subTest("链接本身还在"):
            link = os.path.join(self.root, "课程")
            self.assertTrue(os.path.lexists(link))
            if kind == "symlink":
                self.assertTrue(os.path.islink(link))
        with self.subTest("说明"):
            text = "\n".join(undo.notes)
            self.assertIn("链接", text)
            self.assertIn("已跳过清理", text)
            self.assertEqual(undo.errors, 0, undo.errors_list)

    def test_15_dir_record_failure_does_not_move_or_mark_done(self):
        course = os.path.join(self.root, "课程")
        os.makedirs(course)
        body = "写库失败不能假装整理完成".encode("utf-8")
        digest = hashlib.sha256(body).hexdigest()
        rel = os.path.join("课程", "高等数学", "笔记.txt")
        item = build_item(self.root, "笔记.txt", rel, body)
        untouched = self.plant_untouched()
        storage = self.open_storage()

        def fail_record(*_args, **_kwargs):
            raise sqlite3.OperationalError("simulated directory record failure")

        storage.record_created_dir = fail_record
        blown = None
        result = None
        try:
            result = execute_plan(make_plan(self.root, [item]), storage)
        except Exception as exc:
            blown = exc
        src = os.path.join(self.root, "笔记.txt")
        dst = os.path.join(self.root, rel)
        with self.subTest("不能冒泡成未处理异常"):
            self.assertIsNone(blown, f"写库失败直接抛出：{blown}")
        with self.subTest("文件没有被移动"):
            self.assertEqual(sha256_path(src), digest)
            self.assertFalse(os.path.exists(dst))
        with self.subTest("用户原有目录还在"):
            self.assertTrue(os.path.isdir(course))
        with self.subTest("批次没有标成完成"):
            self.assertIsNotNone(result)
            self.assertEqual(result.moved, 0)
            blob = "\n".join(result.errors) if result is not None else ""
            self.assertIn("数据库记录异常", blob)
            batch = storage.get_latest_batch()
            self.assertIsNotNone(batch)
            self.assertNotEqual(batch.status, "done")
        self.assert_guards([untouched])

    def test_15b_undo_status_write_failure_keeps_preexisting_parent(self):
        course = os.path.join(self.root, "课程")
        os.makedirs(course)
        body = "撤销写库失败".encode("utf-8")
        digest = hashlib.sha256(body).hexdigest()
        rel = os.path.join("课程", "高等数学", "笔记.txt")
        item = build_item(self.root, "笔记.txt", rel, body)
        untouched = self.plant_untouched()
        storage = self.open_storage()
        result = execute_plan(make_plan(self.root, [item]), storage)
        self.assertEqual(result.moved, 1, result.errors)
        src = os.path.join(self.root, "笔记.txt")
        dst = os.path.join(self.root, rel)
        self.assert_roundtrip_moved(src, dst, digest)

        def fail_bulk(*_args, **_kwargs):
            raise sqlite3.OperationalError("simulated undo status failure")

        storage.update_actions_bulk = fail_bulk
        undo = undo_latest_batch(storage)
        self.assertEqual(sha256_path(src), digest)
        self.assertFalse(os.path.exists(dst))
        self.assert_guards([untouched])
        with self.subTest("原有空目录还在"):
            self.assertTrue(os.path.isdir(course))
        with self.subTest("批次没有标成已撤销"):
            batch = storage.get_batch(result.batch_id)
            self.assertNotEqual(batch.status, "undone")
            self.assertFalse(undo.is_complete, undo.summary())
            self.assertTrue(undo.errors_list)

    def test_16_reopen_after_crash_then_undo_keeps_preexisting_parent(self):
        course = os.path.join(self.root, "课程")
        os.makedirs(course)
        body = "中断在移动之后".encode("utf-8")
        digest = hashlib.sha256(body).hexdigest()
        rel = os.path.join("课程", "高等数学", "笔记.txt")
        item = build_item(self.root, "笔记.txt", rel, body)
        untouched = self.plant_untouched()
        storage = self.open_storage()
        result = execute_plan(make_plan(self.root, [item]), storage)
        self.assertEqual(result.moved, 1, result.errors)
        src = os.path.join(self.root, "笔记.txt")
        dst = os.path.join(self.root, rel)
        self.assert_roundtrip_moved(src, dst, digest)
        storage.conn.execute(
            "UPDATE actions SET status=?, error=?, undone_at=? WHERE batch_id=?",
            ("planned", "", "", result.batch_id))
        storage.conn.execute(
            "UPDATE batches SET status=?, finished_at=?, summary=? WHERE id=?",
            ("executing", "", "模拟整理中断", result.batch_id))
        storage.conn.commit()
        storage.close()
        self.storage = None
        reopened = self.open_storage()
        recovered = recover_batch(reopened)
        self.assertGreaterEqual(recovered.recovered_moved, 1, recovered.report)
        self.assertEqual(sha256_path(dst), digest)
        self.assertFalse(os.path.exists(src))
        self.assertTrue(os.path.isdir(course))
        undo = undo_latest_batch(reopened)
        self.assert_restored(src, dst, digest)
        self.assert_guards([untouched])
        with self.subTest("重新打开后原有空目录还在"):
            self.assertTrue(os.path.isdir(course))
        with self.subTest("本次新建的空目录先保留"):
            self.assertTrue(os.path.isdir(os.path.join(course, "高等数学")))
            self.assertIn("所以先保留", "\n".join(undo.notes))
        self.assertEqual(undo.errors, 0, undo.errors_list)
        self.assertEqual(reopened.get_batch(result.batch_id).status, "undone")

    def test_16b_crash_before_move_does_not_delete_user_dirs(self):
        course = os.path.join(self.root, "课程")
        os.makedirs(course)
        body = "中断在移动之前".encode("utf-8")
        digest = hashlib.sha256(body).hexdigest()
        rel = os.path.join("课程", "高等数学", "笔记.txt")
        item = build_item(self.root, "笔记.txt", rel, body)
        untouched = self.plant_untouched()
        storage = self.open_storage()
        result = execute_plan(make_plan(self.root, [item]), storage)
        self.assertEqual(result.moved, 1, result.errors)
        src = os.path.join(self.root, "笔记.txt")
        dst = os.path.join(self.root, rel)
        self.assert_roundtrip_moved(src, dst, digest)
        os.makedirs(os.path.dirname(src), exist_ok=True)
        os.replace(dst, src)
        self.assertEqual(sha256_path(src), digest)
        self.assertFalse(os.path.exists(dst))
        storage.conn.execute(
            "UPDATE actions SET status=? WHERE batch_id=?",
            ("planned", result.batch_id))
        storage.conn.execute(
            "UPDATE batches SET status=?, finished_at=? WHERE id=?",
            ("executing", "", result.batch_id))
        storage.conn.commit()
        storage.close()
        self.storage = None
        reopened = self.open_storage()
        recovered = recover_batch(reopened)
        undo = undo_latest_batch(reopened)
        self.assertEqual(sha256_path(src), digest)
        self.assertFalse(os.path.exists(dst))
        self.assertTrue(os.path.isdir(course))
        self.assertTrue(os.path.isdir(os.path.join(course, "高等数学")))
        self.assertTrue(undo.refused or undo.restored == 0)
        self.assertNotEqual(reopened.get_batch(result.batch_id).status, "done")
        self.assertNotEqual(reopened.get_batch(result.batch_id).status, "undone")
        self.assert_guards([untouched])
        self.assertGreaterEqual(recovered.still_planned, 0)

    def test_17_undo_one_batch_does_not_destroy_another(self):
        source = os.path.join(self.base, "来源")
        target = os.path.join(self.base, "目标库")
        os.makedirs(source)
        os.makedirs(target)
        body_a = "第一批还在目标里".encode("utf-8")
        body_c = "第一批用户后来删掉的文件".encode("utf-8")
        body_b = "第二批要撤销".encode("utf-8")
        digest_a = hashlib.sha256(body_a).hexdigest()
        digest_b = hashlib.sha256(body_b).hexdigest()
        first_items = [
            build_item(source, "甲.txt", os.path.join("共享", "甲.txt"), body_a),
            build_item(source, "丙.txt", os.path.join("空夹", "丙.txt"), body_c),
        ]
        storage = self.open_storage(source)
        first = execute_plan(make_plan(source, first_items, target_root=target), storage)
        self.assertEqual(first.moved, 2, first.errors)
        kept = os.path.join(target, "共享", "甲.txt")
        empty_dir = os.path.join(target, "空夹")
        self.assertEqual(sha256_path(kept), digest_a)
        os.remove(os.path.join(target, "空夹", "丙.txt"))
        self.assertTrue(os.path.isdir(empty_dir))
        empty_ino = os.lstat(empty_dir).st_ino
        second_item = build_item(
            source, os.path.join("空夹", "乙.txt"),
            os.path.join("别处", "乙.txt"), body_b)
        untouched = self.plant_untouched(source)
        second = execute_plan(
            make_plan(source, [second_item], target_root=target), storage)
        self.assertEqual(second.moved, 1, second.errors)
        src_b = os.path.join(source, "空夹", "乙.txt")
        dst_b = os.path.join(target, "别处", "乙.txt")
        self.assert_roundtrip_moved(src_b, dst_b, digest_b)
        os.rmdir(os.path.join(source, "空夹"))
        undo = undo_latest_batch(storage)
        self.assert_restored(src_b, dst_b, digest_b)
        self.assert_guards([untouched])
        with self.subTest("另一批的文件还在"):
            self.assertEqual(sha256_path(kept), digest_a)
            self.assertTrue(os.path.isdir(os.path.join(target, "共享")))
        with self.subTest("另一批创建的空目录没有被这次撤销删掉"):
            self.assertTrue(os.path.isdir(empty_dir))
            self.assertEqual(os.lstat(empty_dir).st_ino, empty_ino)
        with self.subTest("第一批状态没被改成已撤销"):
            self.assertEqual(storage.get_batch(first.batch_id).status, "done")
            self.assertEqual(undo.batch_id, second.batch_id)
        self.assertEqual(undo.errors, 0, undo.errors_list)

    def test_17b_empty_dir_still_targeted_by_another_action_is_kept(self):
        """目录本身仍是另一条未撤销记录的目标时，空了也不能删。"""
        body = "还在空包里的笔记".encode("utf-8")
        digest = hashlib.sha256(body).hexdigest()
        target_rel = os.path.join("课程", "空包", "甲.txt")
        item = build_item(self.root, "甲.txt", target_rel, body)
        untouched = self.plant_untouched()
        storage = self.open_storage()
        result = execute_plan(make_plan(self.root, [item]), storage)
        self.assertEqual(result.moved, 1, result.errors)
        src = os.path.join(self.root, "甲.txt")
        dst = os.path.join(self.root, target_rel)
        self.assert_roundtrip_moved(src, dst, digest)
        empty_dir = os.path.join(self.root, "课程", "空包")
        empty_ino = os.lstat(empty_dir).st_ino
        storage.conn.execute(
            "INSERT INTO actions(batch_id, action_index, source_rel, target_rel, "
            "source_size, source_sha256, status) VALUES(?,?,?,?,?,?,?)",
            (result.batch_id, 1, "仍占用这个文件夹",
             os.path.join("课程", "空包"), 0, "", "moved"))
        storage.conn.commit()
        undo = undo_latest_batch(storage)
        self.assert_restored(src, dst, digest)
        self.assert_guards([untouched])
        self.assertTrue(os.path.isdir(empty_dir), "仍被其他记录占用的空目录被删了")
        self.assertEqual(os.listdir(empty_dir), [])
        self.assertEqual(os.lstat(empty_dir).st_ino, empty_ino)
        self.assertIn("还有其他整理结果", "\n".join(undo.notes))
        self.assertNotEqual(storage.get_batch(result.batch_id).status, "undone")

    def test_18_legacy_database_migrates_without_rebuilding(self):
        body = "旧库迁移".encode("utf-8")
        digest = hashlib.sha256(body).hexdigest()
        target_rel = os.path.join("课程", "高等数学", "旧文件.txt")
        target = os.path.join(self.root, target_rel)
        write_bytes(target, body)
        self._write_legacy_batch(
            self.root,
            source_rel="旧文件.txt",
            target_rel=target_rel,
            body=body,
            created=["课程", os.path.join("课程", "高等数学")],
        )
        storage = self.open_storage()
        with self.subTest("补上身份字段"):
            columns = created_columns(storage)
            for name in ("dev", "ino", "birth_ns", "volume_id", "purpose"):
                self.assertIn(name, columns)
        with self.subTest("再次打开不丢旧记录"):
            batch_id = storage.get_latest_batch().batch_id
            action_count = len(storage.get_actions(batch_id))
            dir_count = len(created_rows(storage))
            storage.close()
            self.storage = None
            again = self.open_storage()
            self.assertEqual(len(again.get_actions(batch_id)), action_count)
            self.assertEqual(len(created_rows(again)), dir_count)
            check = again.conn.execute("PRAGMA quick_check(1)").fetchone()
            self.assertEqual(str(check[0]).lower(), "ok")
            columns = created_columns(again)
            self.assertIn("ino", columns)
        undo = undo_latest_batch(self.storage)
        src = os.path.join(self.root, "旧文件.txt")
        self.assert_restored(src, target, digest)
        with self.subTest("旧记录缺少身份时目录保留"):
            self.assertTrue(os.path.isdir(os.path.join(self.root, "课程", "高等数学")))
        self.assertEqual(undo.errors, 0, undo.errors_list)
        self.assertIn("没有足够信息", "\n".join(undo.notes))

    def test_18b_unreadable_identity_does_not_delete_directory(self):
        body = "身份字段损坏".encode("utf-8")
        digest = hashlib.sha256(body).hexdigest()
        target_rel = os.path.join("课程", "高等数学", "旧文件.txt")
        target = os.path.join(self.root, target_rel)
        write_bytes(target, body)
        self._write_legacy_batch(
            self.root,
            source_rel="旧文件.txt",
            target_rel=target_rel,
            body=body,
            created=[os.path.join("课程", "高等数学"), "课程"],
        )
        storage = self.open_storage()
        columns = created_columns(storage)
        self.assertIn("ino", columns, "旧库迁移后仍然没有身份字段")
        storage.conn.execute("UPDATE created_dirs SET ino=?, purpose=?",
                              ("不是数字", "organize"))
        storage.conn.commit()
        undo = undo_latest_batch(storage)
        src = os.path.join(self.root, "旧文件.txt")
        self.assert_restored(src, target, digest)
        self.assertTrue(os.path.isdir(os.path.join(self.root, "课程")))
        self.assertTrue(os.path.isdir(os.path.join(self.root, "课程", "高等数学")))
        self.assertIn("没有足够信息", "\n".join(undo.notes))
        self.assertEqual(undo.errors, 0, undo.errors_list)

    def test_19_preexisting_is_absent_from_legacy_cleanup_table(self):
        """旧版 SELECT created_dirs 整表时，不能读到用户原来就有的目录。"""
        course = os.path.join(self.root, "课程")
        os.makedirs(course)
        body = "旧版清理表隔离".encode("utf-8")
        item = build_item(
            self.root, "笔记.txt",
            os.path.join("课程", "高等数学", "笔记.txt"), body)
        storage = self.open_storage()
        result = execute_plan(make_plan(self.root, [item]), storage)
        self.assertEqual(result.moved, 1, result.errors)
        legacy = [
            os.path.normpath(row[0]) for row in storage.conn.execute(
                "SELECT rel_path FROM created_dirs ORDER BY id ASC")
        ]
        self.assertNotIn("课程", legacy)
        self.assertIn(os.path.normpath(os.path.join("课程", "高等数学")), legacy)
        notes = [
            os.path.normpath(row[0]) for row in storage.conn.execute(
                "SELECT rel_path FROM dir_notes WHERE purpose = 'preexisting'")
        ]
        self.assertEqual(notes, ["课程"])

    def test_20_unknown_identity_does_not_request_delete(self):
        body = "身份读不到不能删".encode("utf-8")
        digest = hashlib.sha256(body).hexdigest()
        rel = os.path.join("课程", "高等数学", "笔记.txt")
        item = build_item(self.root, "笔记.txt", rel, body)
        target = os.path.join(self.root, rel)
        os.makedirs(os.path.dirname(os.path.dirname(target)))
        storage = self.open_storage()
        ident = executor._real_dir_identity
        requests = []

        def cannot_stat(path):
            if os.path.abspath(path) == os.path.abspath(os.path.dirname(target)):
                return None
            return ident(path)

        def track_remove(path, *args, **kwargs):
            requests.append(str(path))
            raise PermissionError("intercept")

        with patch.object(executor, "_real_dir_identity", side_effect=cannot_stat), \
             patch.object(executor.os, "rmdir", side_effect=track_remove):
            result = execute_plan(make_plan(self.root, [item]), storage)
        src = os.path.join(self.root, "笔记.txt")
        self.assertEqual(result.moved, 0, result.errors)
        self.assertEqual(sha256_path(src), digest)
        self.assertFalse(os.path.exists(target))
        self.assertEqual(requests, [])
        self.assertTrue(any("数据库记录异常" in line or "无法确认身份" in line
                            or "创建目录失败" in line for line in result.errors))

    def test_21_directory_swapped_after_empty_check_is_not_removed(self):
        body = "核对后目录被换掉".encode("utf-8")
        digest = hashlib.sha256(body).hexdigest()
        rel = os.path.join("课程", "高等数学", "笔记.txt")
        item = build_item(self.root, "笔记.txt", rel, body)
        os.makedirs(os.path.join(self.root, "课程"))
        storage = self.open_storage()
        result = execute_plan(make_plan(self.root, [item]), storage)
        self.assertEqual(result.moved, 1, result.errors)
        src = os.path.join(self.root, "笔记.txt")
        target = os.path.join(self.root, rel)
        self.assert_roundtrip_moved(src, target, digest)
        created = os.path.dirname(target)
        planned_ino = os.lstat(created).st_ino
        relocated = os.path.join(os.path.dirname(created), "整理时创建的原目录")
        requests = []
        original_listdir = os.listdir

        def swap_after_observe(path):
            entries = original_listdir(path)
            if (os.path.abspath(path) == os.path.abspath(created)
                    and not entries and not os.path.exists(relocated)):
                os.rename(created, relocated)
                os.mkdir(created)
            return entries

        def track_remove(path, *args, **kwargs):
            requests.append(str(path))
            raise PermissionError("intercept")

        with patch.object(executor.os, "listdir", side_effect=swap_after_observe), \
             patch.object(executor.os, "rmdir", side_effect=track_remove):
            undo = undo_latest_batch(storage)
        self.assertTrue(os.path.isdir(relocated))
        self.assertEqual(os.lstat(relocated).st_ino, planned_ino)
        self.assertNotEqual(os.lstat(created).st_ino, planned_ino)
        self.assertEqual(sha256_path(src), digest)
        self.assertFalse(os.path.exists(target))
        self.assertEqual(undo.restored, 1)
        self.assertEqual(storage.get_batch(result.batch_id).actions[0].status, "undone")
        self.assertEqual(requests, [])

    def test_22_double_root_link_target_is_not_moved(self):
        source = os.path.join(self.base, "来源")
        dest = os.path.join(self.base, "目标")
        os.makedirs(source)
        os.makedirs(dest)
        body = "目标根变成链接".encode("utf-8")
        digest = hashlib.sha256(body).hexdigest()
        rel = os.path.join("课程", "高等数学", "笔记.txt")
        item = build_item(source, "笔记.txt", rel, body)
        storage = self.open_storage(source)
        result = execute_plan(make_plan(source, [item], target_root=dest), storage)
        self.assertEqual(result.moved, 1, result.errors)
        src = os.path.join(source, "笔记.txt")
        target = os.path.join(dest, rel)
        self.assert_roundtrip_moved(src, target, digest)
        other = os.path.join(self.base, "移动过的目标")
        os.rename(dest, other)
        os.symlink(other, dest, target_is_directory=True)
        with patch.object(executor, "_move_file_between_roots",
                          return_value=(False, "intercept", True)) as move:
            undo = undo_latest_batch(storage)
        self.assertFalse(os.path.exists(src))
        self.assertEqual(sha256_path(os.path.join(other, rel)), digest)
        self.assertEqual(undo.restored, 0)
        self.assertNotEqual(storage.get_batch(result.batch_id).status, "undone")
        self.assertEqual(move.call_count, 0)
        self.assertTrue(undo.errors_list or undo.refused)

    def test_23_temp_clear_failure_returns_result(self):
        body = "清临时记录失败".encode("utf-8")
        digest = hashlib.sha256(body).hexdigest()
        rel = os.path.join("课程", "高等数学", "笔记.txt")
        item = build_item(self.root, "笔记.txt", rel, body)
        storage = self.open_storage()
        result = execute_plan(make_plan(self.root, [item]), storage)
        self.assertEqual(result.moved, 1, result.errors)
        src = os.path.join(self.root, "笔记.txt")
        target = os.path.join(self.root, rel)
        self.assert_roundtrip_moved(src, target, digest)
        set_temp = storage.set_action_temp

        def fail_when_clearing(batch_id, action_index, temp_rel, *args, **kwargs):
            if not temp_rel:
                raise sqlite3.OperationalError("synthetic temp status write failure")
            return set_temp(batch_id, action_index, temp_rel, *args, **kwargs)

        fault = None
        undo = None
        try:
            with patch.object(storage, "set_action_temp", side_effect=fail_when_clearing):
                undo = undo_latest_batch(storage)
        except sqlite3.OperationalError as exc:
            fault = str(exc)
        self.assertEqual(sha256_path(src), digest)
        self.assertFalse(os.path.exists(target))
        self.assertIsNone(fault)
        self.assertIsNotNone(undo)
        self.assertFalse(undo.is_complete)
        self.assertTrue(undo.errors_list)
        self.assertTrue(os.path.isdir(os.path.join(self.root, "课程")))

    def test_24_batch_status_failure_returns_result(self):
        body = "批次收尾写库失败".encode("utf-8")
        digest = hashlib.sha256(body).hexdigest()
        rel = os.path.join("课程", "高等数学", "笔记.txt")
        item = build_item(self.root, "笔记.txt", rel, body)
        storage = self.open_storage()
        result = execute_plan(make_plan(self.root, [item]), storage)
        self.assertEqual(result.moved, 1, result.errors)
        src = os.path.join(self.root, "笔记.txt")
        target = os.path.join(self.root, rel)
        self.assert_roundtrip_moved(src, target, digest)
        update = storage.update_batch_status

        def fail_when_completing(batch_id, status, *args, **kwargs):
            if status == "undone":
                raise sqlite3.OperationalError("synthetic final batch write failure")
            return update(batch_id, status, *args, **kwargs)

        fault = None
        undo = None
        try:
            with patch.object(storage, "update_batch_status",
                              side_effect=fail_when_completing):
                undo = undo_latest_batch(storage)
        except sqlite3.OperationalError as exc:
            fault = str(exc)
        self.assertEqual(sha256_path(src), digest)
        self.assertFalse(os.path.exists(target))
        self.assertIsNone(fault)
        self.assertIsNotNone(undo)
        self.assertFalse(undo.is_complete)
        self.assertTrue(undo.errors_list)
        persisted = storage.get_batch(result.batch_id)
        self.assertNotEqual(persisted.status, "done")
        retry = undo_latest_batch(storage)
        self.assertEqual(sha256_path(src), digest)
        self.assertEqual(retry.restored, 0)
        self.assertNotEqual(storage.get_batch(result.batch_id).status, "done")

    def organize_notes(self, storage, *names):
        paths = []
        items = []
        for name in names:
            source_rel = name + ".txt"
            target_rel = os.path.join("课程", name, source_rel)
            body = ("合成笔记 " + name).encode()
            items.append(build_item(self.root, source_rel, target_rel, body))
            paths.append((os.path.join(self.root, source_rel),
                          os.path.join(self.root, target_rel),
                          hashlib.sha256(body).hexdigest()))
        result = execute_plan(make_plan(self.root, items), storage)
        self.assertEqual(result.moved, len(names), result.errors)
        for src, dest, digest in paths:
            self.assert_roundtrip_moved(src, dest, digest)
        return result.batch_id, paths

    def test_batch_summary_failure_requires_check_after_reopen(self):
        from storage import BATCH_UNDO_NEEDS_CHECK

        storage = self.open_storage()
        bid, paths = self.organize_notes(storage, "待核对")
        previous_summary = storage.get_batch(bid).summary
        storage.conn.execute("""
            CREATE TEMP TRIGGER fail_summary BEFORE UPDATE OF summary ON batches
            BEGIN SELECT RAISE(ABORT, 'synthetic summary failure'); END
        """)
        result = undo_latest_batch(storage)
        self.assertEqual(result.restored, 1)
        self.assertTrue(result.needs_reconciliation)
        self.assertFalse(result.is_complete)
        self.assert_restored(*paths[0])
        reopened = self.open_storage()
        batch = reopened.get_batch(bid)
        self.assertEqual(batch.status, BATCH_UNDO_NEEDS_CHECK)
        self.assertEqual(batch.summary, previous_summary)
        self.assertEqual(batch.actions[0].status, "undone")
        self.assertTrue(undo_latest_batch(reopened).refused)
        # 核对不移动文件，重复核对也不能重写终态。
        for _ in range(2):
            checked = recover_batch(reopened, bid)
            self.assertEqual(checked.batch_status_after, "undone", checked.report)
            self.assert_restored(*paths[0])
        self.assert_guards()

    def test_second_status_write_failure_rolls_back_entire_group(self):
        from storage import BATCH_UNDO_NEEDS_CHECK

        storage = self.open_storage()
        bid, paths = self.organize_notes(storage, "甲", "乙", "丙")
        storage.conn.execute("""
            CREATE TEMP TRIGGER fail_second_action BEFORE UPDATE OF status ON actions
            WHEN OLD.action_index = 1 AND NEW.status = 'undone'
            BEGIN SELECT RAISE(ABORT, 'synthetic second action failure'); END
        """)
        with patch.object(executor, "_DB_FLUSH_EVERY", 2):
            result = undo_latest_batch(storage)
        self.assertEqual(result.restored, 2)
        self.assertTrue(result.needs_reconciliation)
        for row in paths[:2]:
            self.assert_restored(*row)
        self.assert_roundtrip_moved(*paths[2])
        reopened = self.open_storage()
        batch = reopened.get_batch(bid)
        self.assertEqual(batch.status, BATCH_UNDO_NEEDS_CHECK)
        self.assertEqual([action.status for action in batch.actions], ["moved"] * 3)
        check = recover_batch(reopened, bid)
        self.assertEqual(check.batch_status_after, "partial_undone", check.report)
        self.assertEqual([a.status for a in reopened.get_batch(bid).actions],
                         ["undone", "undone", "moved"])
        next_undo = undo_latest_batch(reopened)
        self.assertEqual(next_undo.restored, 1)
        self.assertTrue(next_undo.is_complete, next_undo.errors_list)
        for row in paths:
            self.assert_restored(*row)
        self.assert_guards()

    def test_history_can_check_failed_batch_then_undo_earlier_batch(self):
        from types import SimpleNamespace
        from PySide6.QtWidgets import QApplication, QMessageBox
        from main import HistoryDialog

        app = QApplication.instance() or QApplication([])
        storage = self.open_storage()
        old, old_paths = self.organize_notes(storage, "较早")
        recent, recent_paths = self.organize_notes(storage, "最近")
        storage.conn.execute("""
            CREATE TEMP TRIGGER fail_final_status BEFORE UPDATE OF status ON batches
            WHEN NEW.status = 'undone'
            BEGIN SELECT RAISE(ABORT, 'synthetic final status failure'); END
        """)
        self.assertTrue(undo_latest_batch(storage).needs_reconciliation)
        self.assert_restored(*recent_paths[0])
        storage = self.open_storage()
        launched = []
        window = SimpleNamespace(
            task=SimpleNamespace(busy=False), _close_pending=False,
            _closing=False, _storage=storage, _current_root=lambda: self.root,
            recover_interrupted_batch=launched.append)
        dialog = HistoryDialog(window)
        self.addCleanup(dialog.close)
        self.assertEqual(dialog._selected_batch_id, recent)
        self.assertTrue(dialog.btn_recover.isEnabled())
        self.assertFalse(dialog.btn_undo.isEnabled())
        self.assertFalse(dialog.btn_undo_files.isEnabled())
        with patch.object(QMessageBox, "question", return_value=QMessageBox.Yes):
            dialog._on_recover()
        self.assertEqual(launched, [recent])
        self.assertEqual(recover_batch(storage, launched[0]).batch_status_after, "undone")
        self.assert_roundtrip_moved(*old_paths[0])
        earlier_undo = undo_latest_batch(storage)
        self.assertEqual(earlier_undo.batch_id, old)
        self.assertTrue(earlier_undo.is_complete, earlier_undo.errors_list)
        self.assert_restored(*old_paths[0])
        self.assert_restored(*recent_paths[0])
        self.assert_guards()
        app.processEvents()

    def test_check_preserves_occupied_path_until_it_can_be_verified(self):
        from storage import BATCH_UNDO_NEEDS_CHECK

        storage = self.open_storage()
        bid, paths = self.organize_notes(storage, "待确认文件")
        source, dest, original = paths[0]
        self.assertTrue(storage.begin_undo(bid, "done"))
        occupied = write_bytes(source, b"independent user-owned document")
        checked = recover_batch(storage, bid)
        self.assertEqual(checked.batch_status_after, BATCH_UNDO_NEEDS_CHECK)
        self.assertEqual(checked.paused, 1)
        self.assertEqual(storage.get_batch(bid).actions[0].status, "moved")
        self.assertEqual(sha256_path(source), occupied)
        self.assertEqual(sha256_path(dest), original)
        self.assert_guards()

    def _write_legacy_batch(self, root: str, source_rel: str, target_rel: str,
                            body: bytes, created: list):
        db_dir = os.path.join(root, ".organizer")
        os.makedirs(db_dir, exist_ok=True)
        connection = sqlite3.connect(os.path.join(db_dir, "history.db"))
        connection.executescript("""
            CREATE TABLE batches (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                root TEXT NOT NULL,
                mode TEXT NOT NULL,
                status TEXT NOT NULL,
                created_at TEXT NOT NULL,
                finished_at TEXT DEFAULT '',
                rules_json TEXT DEFAULT '',
                summary TEXT DEFAULT ''
            );
            CREATE TABLE actions (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                batch_id INTEGER NOT NULL,
                action_index INTEGER NOT NULL,
                source_rel TEXT NOT NULL,
                target_rel TEXT NOT NULL,
                source_size INTEGER NOT NULL,
                source_sha256 TEXT NOT NULL,
                status TEXT NOT NULL,
                error TEXT DEFAULT '',
                executed_at TEXT DEFAULT '',
                undone_at TEXT DEFAULT '',
                UNIQUE(batch_id, action_index)
            );
            CREATE TABLE created_dirs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                batch_id INTEGER NOT NULL,
                rel_path TEXT NOT NULL
            );
        """)
        cursor = connection.execute(
            "INSERT INTO batches(root, mode, status, created_at, finished_at, "
            "rules_json, summary) VALUES(?,?,?,?,?,?,?)",
            (root, "by_type", "done", "2026-01-01T10:00:00",
             "2026-01-01T10:01:00", "[]", "旧批次"))
        batch_id = cursor.lastrowid
        target_abs = os.path.join(root, target_rel)
        connection.execute(
            "INSERT INTO actions(batch_id, action_index, source_rel, target_rel, "
            "source_size, source_sha256, status, executed_at) "
            "VALUES(?,?,?,?,?,?,?,?)",
            (batch_id, 0, source_rel, target_rel, len(body),
             hashlib.sha256(body).hexdigest(), "moved", "2026-01-01T10:00:30"))
        for rel in created:
            connection.execute(
                "INSERT INTO created_dirs(batch_id, rel_path) VALUES(?, ?)",
                (batch_id, rel))
        connection.commit()
        connection.close()


if __name__ == "__main__":
    unittest.main(verbosity=2)
