"""第06批：本地版本备份与安全恢复。"""

from __future__ import annotations

import errno
import hashlib
import json
import os
import shutil
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

SRC = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if SRC not in sys.path:
    sys.path.insert(0, SRC)

from backup_store import (  # noqa: E402
    load_manifest,
    validate_restore_rel_path,
    vault_paths,
    verify_objects,
)
from backup_service import (  # noqa: E402
    list_backup_versions,
    preview_backup,
    restore_version,
    run_backup,
    verify_version,
)
from tests.manifest_tool import compare_manifests, fs_manifest  # noqa: E402

try:
    from ._paths import make_dir_link, symlinks_supported
except ImportError:  # 直接执行本文件时没有包上下文
    from _paths import make_dir_link, symlinks_supported


def _sha(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        h.update(f.read())
    return h.hexdigest()


def _write(root: str, rel: str, text: str) -> str:
    path = os.path.join(root, rel)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        f.write(text)
    return path


class ProductBackupTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="archivebox_backup_")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.source = os.path.join(self.tmp, "source")
        self.vault = os.path.join(self.tmp, "vault")
        os.makedirs(self.source)
        _write(self.source, "docs/甲.txt", "第一版内容\n")
        _write(self.source, "docs/乙.txt", "不变文件\n")
        self.sentinel = os.path.join(self.tmp, "范围外哨兵.txt")
        with open(self.sentinel, "w", encoding="utf-8") as f:
            f.write("哨兵\n")
        self.sentinel_sha = _sha(self.sentinel)

    def test_two_versions_restore_match_independent_manifests(self):
        before_v1, _, _ = fs_manifest(self.source)
        r1 = run_backup(self.source, self.vault)
        self.assertTrue(r1.recoverable, r1.errors)
        vid1 = r1.version_id

        path_a = os.path.join(self.source, "docs", "甲.txt")
        with open(path_a, "w", encoding="utf-8") as f:
            f.write("第二版内容\n")
        _write(self.source, "docs/新增.txt", "v2 only\n")
        before_v2, _, _ = fs_manifest(self.source)

        r2 = run_backup(self.source, self.vault)
        self.assertTrue(r2.recoverable, r2.errors)
        vid2 = r2.version_id
        self.assertNotEqual(vid1, vid2)

        dest1 = os.path.join(self.tmp, "restore_v1")
        dest2 = os.path.join(self.tmp, "restore_v2")
        os.makedirs(dest1)
        os.makedirs(dest2)

        rr1 = restore_version(self.vault, vid1, dest1)
        rr2 = restore_version(self.vault, vid2, dest2)
        self.assertTrue(rr1.ok, rr1.errors)
        self.assertTrue(rr2.ok, rr2.errors)

        man1, err1, _ = fs_manifest(dest1)
        man2, err2, _ = fs_manifest(dest2)
        self.assertEqual(err1, [])
        self.assertEqual(err2, [])

        cmp1 = compare_manifests(before_v1, man1)
        cmp2 = compare_manifests(before_v2, man2)
        self.assertTrue(cmp1["ok"], cmp1)
        self.assertTrue(cmp2["ok"], cmp2)

        restored = os.path.join(dest1, "docs", "甲.txt")
        with open(restored, "w", encoding="utf-8") as f:
            f.write("篡改恢复副本\n")
        self.assertNotEqual(_sha(path_a), _sha(restored))
        vpaths = vault_paths(self.vault)
        m1 = load_manifest(vpaths, vid1)
        ok, _ = verify_objects(vpaths, m1)
        self.assertTrue(ok)
        self.assertEqual(_sha(self.sentinel), self.sentinel_sha)

    def test_incremental_reuse_and_source_unchanged(self):
        snap = {}
        for dirpath, _, names in os.walk(self.source):
            for n in names:
                p = os.path.join(dirpath, n)
                snap[os.path.relpath(p, self.source)] = _sha(p)
        r1 = run_backup(self.source, self.vault)
        r2 = run_backup(self.source, self.vault)
        self.assertGreater(r2.reused_objects, 0)
        self.assertEqual(r2.new_bytes, 0)
        for rel, digest in snap.items():
            self.assertEqual(_sha(os.path.join(self.source, rel)), digest)

    def test_cancel_before_manifest_not_recoverable_complete(self):
        cancel = threading.Event()

        def progress(_i, _t, _rel):
            cancel.set()

        report = run_backup(
            self.source, self.vault,
            cancel_event=cancel, progress_cb=progress)
        self.assertTrue(report.cancelled or report.state == "incomplete")
        versions = list_backup_versions(self.vault, recoverable_only=True)
        self.assertEqual(len(versions), 0)
        if report.version_id:
            vr = verify_version(self.vault, report.version_id)
            self.assertFalse(vr.ok)

    def test_interrupt_incomplete_manifest_only(self):
        r1 = run_backup(self.source, self.vault)
        vpaths = vault_paths(self.vault)
        mpath = os.path.join(
            vpaths["versions"], r1.version_id, "manifest.json")
        with open(mpath, "r", encoding="utf-8") as f:
            data = json.load(f)
        data["state"] = "incomplete"
        bad = mpath + ".incomplete"
        with open(bad, "w", encoding="utf-8") as f:
            json.dump(data, f)
        try:
            os.remove(mpath)
        except OSError:
            pass
        loaded = load_manifest(vpaths, r1.version_id)
        self.assertIsNotNone(loaded)
        self.assertFalse(loaded.recoverable)

    def test_tampered_object_and_missing_object(self):
        r1 = run_backup(self.source, self.vault)
        vpaths = vault_paths(self.vault)
        m = load_manifest(vpaths, r1.version_id)
        self.assertIsNotNone(m)
        entry = next(e for e in m.files if e.sha256)
        obj = os.path.join(vpaths["objects"], entry.object_ref)
        with open(obj, "wb") as f:
            f.write(b"tampered")
        vr = verify_version(self.vault, r1.version_id)
        self.assertFalse(vr.ok)
        os.remove(obj)
        vr2 = verify_version(self.vault, r1.version_id)
        self.assertFalse(vr2.ok)

    def test_malicious_manifest_path_escape_rejected_on_restore(self):
        r1 = run_backup(self.source, self.vault)
        vpaths = vault_paths(self.vault)
        mpath = os.path.join(
            vpaths["versions"], r1.version_id, "manifest.json")
        with open(mpath, "r", encoding="utf-8") as f:
            data = json.load(f)
        data["files"].append({
            "rel_path": "../../逃逸.txt",
            "size": 4,
            "sha256": "ab" * 32,
            "mtime_ns": 0,
            "mode": 0,
            "object_ref": "ab/" + "ab" * 32,
            "is_symlink": False,
            "link_target": "",
        })
        with open(mpath, "w", encoding="utf-8") as f:
            json.dump(data, f)
        dest = os.path.join(self.tmp, "restore_escape")
        os.makedirs(dest)
        rr = restore_version(self.vault, r1.version_id, dest)
        self.assertFalse(rr.ok)
        self.assertTrue(
            any("逃逸" in e or "路径" in e for e in rr.errors))

    def test_restore_refuses_nonempty_target(self):
        r1 = run_backup(self.source, self.vault)
        dest = os.path.join(self.tmp, "restore_nonempty")
        os.makedirs(dest)
        _write(dest, "已有.txt", "block\n")
        rr = restore_version(self.vault, r1.version_id, dest)
        self.assertFalse(rr.ok)
        self.assertIn("非空", " ".join(rr.errors))

    def test_vault_overlap_rejected(self):
        nested = os.path.join(self.source, "inner_vault")
        os.makedirs(nested)
        prev = preview_backup(self.source, nested)
        self.assertFalse(prev.ok)
        self.assertTrue(prev.placement_errors)

    def test_protected_prefix_excluded_unless_authorized(self):
        prot = os.path.join(self.source, "protected_proj")
        os.makedirs(prot)
        _write(prot, "secret.txt", "protected\n")
        policy = {
            "exclude_dir_names": list(__import__(
                "index_policy", fromlist=["DEFAULT_EXCLUDE_DIR_NAMES"]
            ).DEFAULT_EXCLUDE_DIR_NAMES),
            "exclude_file_names": [],
            "readonly_include": [],
            "metadata_only": [],
            "deny_read": [],
            "protected_prefixes": ["protected_proj"],
        }
        r_no = run_backup(self.source, self.vault, policy=policy)
        self.assertTrue(r_no.recoverable)
        m_no = load_manifest(vault_paths(self.vault), r_no.version_id)
        exc_paths = {x.get("path", "") for x in (m_no.excluded if m_no else [])}
        self.assertIn("protected_proj/secret.txt", exc_paths)
        vault2 = os.path.join(self.tmp, "vault2")
        r_yes = run_backup(
            self.source, vault2, policy=policy,
            protected_allow={"protected_proj"})
        m = load_manifest(vault_paths(vault2), r_yes.version_id)
        paths = {e.rel_path for e in m.files}
        self.assertIn("protected_proj/secret.txt", paths)

    def test_validate_restore_paths(self):
        self.assertTrue(validate_restore_rel_path("../x"))
        self.assertTrue(validate_restore_rel_path("/abs"))
        self.assertTrue(validate_restore_rel_path("ok/../bad"))
        self.assertFalse(validate_restore_rel_path("docs/正常.txt"))

    def test_preview_counts_and_metadata_support(self):
        p = preview_backup(self.source, self.vault)
        self.assertTrue(p.ok, p.errors + p.placement_errors)
        self.assertEqual(p.file_count, 2)
        self.assertGreater(p.total_bytes, 0)
        self.assertIn("note", p.metadata_support)
        self.assertFalse(p.metadata_support.get("xattrs"))

    def test_restore_does_not_mkdir_through_symlink(self):
        r1 = run_backup(self.source, self.vault)
        outside = os.path.join(self.tmp, "outside")
        os.makedirs(outside)
        vpaths = vault_paths(self.vault)
        mpath = os.path.join(vpaths["versions"], r1.version_id, "manifest.json")
        with open(mpath, "r", encoding="utf-8") as handle:
            data = json.load(handle)
        data["files"] = [
            {
                "rel_path": "a",
                "size": 0,
                "sha256": "",
                "mtime_ns": 0,
                "mode": 0,
                "object_ref": "",
                "is_symlink": True,
                "link_target": outside,
            },
            {
                "rel_path": "a/created_outside/f.txt",
                "size": 4,
                "sha256": "ab" * 32,
                "mtime_ns": 0,
                "mode": 0,
                "object_ref": "ab/" + "ab" * 32,
                "is_symlink": False,
                "link_target": "",
            },
        ]
        with open(mpath, "w", encoding="utf-8") as handle:
            json.dump(data, handle)
        dest = os.path.join(self.tmp, "restore_link")
        os.makedirs(dest)
        report = restore_version(self.vault, r1.version_id, dest)
        self.assertFalse(report.ok)
        self.assertFalse(os.path.isdir(os.path.join(outside, "created_outside")))

    def _restore_fixture(self):
        backup = run_backup(self.source, self.vault)
        self.assertTrue(backup.recoverable, backup.errors)
        manifest = load_manifest(vault_paths(self.vault), backup.version_id)
        self.assertIsNotNone(manifest)
        return manifest, os.path.join(self.tmp, "restore")

    def _assert_intact(self, manifest):
        for entry in manifest.files:
            self.assertEqual(_sha(os.path.join(self.source, entry.rel_path)), entry.sha256)
        ok, errors = verify_objects(vault_paths(self.vault), manifest)
        self.assertTrue(ok, errors)
        self.assertEqual(_sha(self.sentinel), self.sentinel_sha)

    def _restore_suffix_first(self, rel):
        _write(self.source, rel, "合法名称\n")
        manifest, dest = self._restore_fixture()
        manifest.files.sort(key=lambda e: e.rel_path != rel)
        self.assertEqual(manifest.files[0].rel_path, rel)
        with patch("backup_service.load_manifest", return_value=manifest):
            result = restore_version(self.vault, manifest.version_id, dest)
        self.assertTrue(result.ok, result.errors)
        self.assertEqual(result.restored, 3)
        actual = {os.path.relpath(os.path.join(root, name), dest).replace(os.sep, "/"):
                  _sha(os.path.join(root, name))
                  for root, _, names in os.walk(dest) for name in names}
        self.assertEqual(actual, {e.rel_path: e.sha256 for e in manifest.files})
        self._assert_intact(manifest)

    def test_restore_preserves_legitimate_restoring_names(self):
        self._restore_suffix_first("docs/甲.txt.restoring")

    def test_restore_preserves_legitimate_restoring_directory(self):
        self._restore_suffix_first("docs/甲.txt.restoring/说明.txt")

    def test_restore_preserves_file_mtime(self):
        rel = "docs/甲.txt"
        src = os.path.join(self.source, rel)
        ns = 1_600_000_000_123_456_789
        os.utime(src, ns=(ns, ns))
        if os.name != "nt":
            os.chmod(src, 0o640)
        manifest, dest = self._restore_fixture()
        result = restore_version(self.vault, manifest.version_id, dest)
        self.assertTrue(result.ok, result.errors)
        restored = os.stat(os.path.join(dest, rel))
        self.assertEqual(restored.st_mtime_ns, os.stat(src).st_mtime_ns)
        if os.name != "nt":
            self.assertEqual(restored.st_mode & 0o777, 0o640)
        self._assert_intact(manifest)

    def test_restore_does_not_replace_late_destination(self):
        import executor

        manifest, dest = self._restore_fixture()
        current = []
        occupied = []

        def progress(_index, _total, rel):
            current.append(os.path.join(dest, rel))

        def intercept(publish):
            def occupy_then_publish(tmp, target):
                if current and not occupied and os.path.normpath(target) == os.path.normpath(current[-1]):
                    with open(target, "xb") as f:
                        f.write(b"keep")
                    occupied.append(target)
                return publish(tmp, target)
            return occupy_then_publish

        # 在旧版和新版的最后一步都插入同一个冲突，不能提前到第一次检查之前。
        with patch("os.replace", intercept(os.replace)), \
                patch.object(executor, "_rename_no_replace", intercept(executor._rename_no_replace)):
            result = restore_version(self.vault, manifest.version_id, dest, progress_cb=progress)
        self.assertEqual(len(occupied), 1, result.errors)
        with open(occupied[0], "rb") as f:
            self.assertEqual(f.read(), b"keep")
        self.assertFalse(result.ok)
        self.assertEqual(result.restored, 0)
        self.assertIn("占用", " ".join(result.errors))
        self.assertEqual(os.listdir(os.path.dirname(occupied[0])), [os.path.basename(occupied[0])])
        self._assert_intact(manifest)

    def test_restore_does_not_touch_replaced_temp(self):
        manifest, dest = self._restore_fixture()
        folder = os.path.join(dest, "docs")
        replaced = []

        class SwapDuringRestore:
            def is_set(self):
                if not replaced and os.path.isdir(folder):
                    for name in os.listdir(folder):
                        tmp = os.path.join(folder, name)
                        if not name.endswith(".restoring") or not os.path.getsize(tmp):
                            continue
                        try:
                            os.rename(tmp, tmp + ".original")
                        except PermissionError:
                            continue  # Windows 需等到文件句柄关闭。
                        with open(tmp, "xb") as f:
                            f.write(b"keep")
                        replaced.append(tmp)
                        break
                return False

        result = restore_version(self.vault, manifest.version_id, dest,
                                 cancel_event=SwapDuringRestore())
        self.assertEqual(len(replaced), 1, result.errors)
        self.assertTrue(os.path.isfile(replaced[0]), "替换后的暂存名被误删")
        with open(replaced[0], "rb") as f:
            self.assertEqual(f.read(), b"keep")
        self.assertFalse(result.ok)
        self.assertEqual(result.restored, 0)
        self.assertIn("替换", " ".join(result.errors))
        for entry in manifest.files:
            self.assertFalse(os.path.lexists(os.path.join(dest, entry.rel_path)))
        self._assert_intact(manifest)

    def test_restore_rechecks_parent_after_object_verification(self):
        from backup_store import object_exists

        manifest, dest = self._restore_fixture()
        outside = os.path.join(self.tmp, "outside")
        os.mkdir(outside)
        parent = os.path.join(dest, "docs")

        def swap_parent(paths, digest):
            valid = object_exists(paths, digest)
            os.rename(parent, parent + ".original")
            make_dir_link(outside, parent)
            return valid

        with patch("backup_service.object_exists", side_effect=swap_parent):
            result = restore_version(self.vault, manifest.version_id, dest)
        self.assertTrue(os.path.isdir(parent + ".original"))
        self.assertEqual(os.listdir(outside), [])
        self.assertFalse(result.ok)
        self.assertEqual(result.restored, 0)
        self._assert_intact(manifest)

    def test_restore_rejects_replaced_root(self):
        manifest, dest = self._restore_fixture()

        def progress(index, _total, _rel):
            if index == 1:
                os.rename(dest, dest + ".original")
                os.mkdir(dest)

        result = restore_version(self.vault, manifest.version_id, dest, progress_cb=progress)
        self.assertEqual(os.listdir(dest), [])
        self.assertFalse(result.ok)
        self.assertEqual(result.restored, 0)
        self._assert_intact(manifest)

    def test_restore_checks_size_and_reports_partial_result(self):
        manifest, dest = self._restore_fixture()
        first, second = manifest.files
        second.size += 1
        with patch("backup_service.load_manifest", return_value=manifest):
            result = restore_version(self.vault, manifest.version_id, dest)
        self.assertFalse(result.ok)
        self.assertEqual(result.restored, 1)
        self.assertEqual(result.restored_paths, [first.rel_path])
        self.assertEqual(_sha(os.path.join(dest, first.rel_path)), first.sha256)
        self.assertEqual(os.listdir(os.path.join(dest, "docs")), [os.path.basename(first.rel_path)])
        again = restore_version(self.vault, manifest.version_id, dest)
        self.assertFalse(again.ok)
        self.assertIn("非空", " ".join(again.errors))
        retry = restore_version(self.vault, manifest.version_id, dest + "-retry")
        self.assertTrue(retry.ok, retry.errors)
        self.assertEqual(retry.restored, 2)
        self._assert_intact(manifest)

    def test_restore_corrupt_object_is_not_published(self):
        manifest, dest = self._restore_fixture()
        entry = manifest.files[0]
        obj = os.path.join(vault_paths(self.vault)["objects"], entry.object_ref)
        with open(obj, "wb") as f:
            f.write(b"x" * entry.size)
        damaged = _sha(obj)
        for recheck in (False, True):
            with self.subTest(after_object_check=recheck):
                # 第二次模拟初检通过后对象内容变化，仍需读回暂存文件核验哈希。
                with patch("backup_service.object_exists", return_value=recheck):
                    result = restore_version(self.vault, manifest.version_id, dest)
                self.assertFalse(result.ok)
                self.assertEqual(result.restored, 0)
                self.assertEqual(os.listdir(os.path.join(dest, "docs")), [])
                self.assertEqual(_sha(obj), damaged)
                self.assertEqual(_sha(os.path.join(self.source, entry.rel_path)), entry.sha256)

    def test_restore_without_exclusive_rename(self):
        manifest, dest = self._restore_fixture()
        with patch("executor._rename_no_replace", return_value=("unsupported", "")), \
                patch("os.link", wraps=os.link) as link:
            result = restore_version(self.vault, manifest.version_id, dest)
        self.assertTrue(result.ok, result.errors)
        self.assertEqual(link.call_count, 2)
        self.assertEqual(result.restored, 2)
        self.assertCountEqual(os.listdir(os.path.join(dest, "docs")), ["甲.txt", "乙.txt"])
        for entry in manifest.files:
            self.assertEqual(_sha(os.path.join(dest, entry.rel_path)), entry.sha256)
        self._assert_intact(manifest)

    def test_restore_refuses_when_no_exclusive_publish_available(self):
        manifest, dest = self._restore_fixture()
        with patch("executor._rename_no_replace", return_value=("unsupported", "")), \
                patch("os.link", side_effect=OSError(errno.ENOTSUP, "unsupported")):
            result = restore_version(self.vault, manifest.version_id, dest)
        self.assertFalse(result.ok)
        self.assertEqual(result.restored, 0)
        self.assertEqual(os.listdir(os.path.join(dest, "docs")), [])
        self._assert_intact(manifest)

    def test_restore_no_space_after_staging(self):
        manifest, dest = self._restore_fixture()
        with patch("os.utime", side_effect=OSError(errno.ENOSPC, "no space")) as update:
            result = restore_version(self.vault, manifest.version_id, dest)
        self.assertTrue(update.called)
        self.assertFalse(result.ok)
        self.assertEqual(result.restored, 0)
        self.assertIn("no space", " ".join(result.errors))
        self.assertEqual(os.listdir(os.path.join(dest, "docs")), [])
        self._assert_intact(manifest)

    def test_restore_records_timestamp_rounding(self):
        manifest, dest = self._restore_fixture()
        utime = os.utime

        def round_seconds(path, *, ns, **kwargs):
            return utime(path, ns=(ns[0], ns[1] // 10**9 * 10**9), **kwargs)

        manifest.files[0].mtime_ns = 1_600_000_000_123_456_789
        with patch("backup_service.load_manifest", return_value=manifest), \
                patch("os.utime", side_effect=round_seconds):
            result = restore_version(self.vault, manifest.version_id, dest)
        self.assertTrue(result.ok, result.errors)
        restored = os.stat(os.path.join(dest, manifest.files[0].rel_path))
        self.assertEqual(restored.st_mtime_ns, 1_600_000_000_000_000_000)
        self.assertTrue(result.warnings)
        self._assert_intact(manifest)

    def test_restore_rejects_same_size_change_after_verification(self):
        old_time = 1_600_000_000
        for name in ("甲.txt", "乙.txt"):
            os.utime(os.path.join(self.source, "docs", name), (old_time, old_time))
        manifest, dest = self._restore_fixture()
        folder = os.path.join(dest, "docs")
        changed = []

        class ChangeVerifiedFile:
            def is_set(self):
                if not changed and os.path.isdir(folder):
                    for name in os.listdir(folder):
                        path = os.path.join(folder, name)
                        if name.endswith(".restoring") and os.stat(path).st_mtime == old_time:
                            with open(path, "r+b") as f:
                                f.write(b"x")
                            os.utime(path, (old_time + 10, old_time + 10))
                            changed.append(path)
                            break
                return False

        result = restore_version(self.vault, manifest.version_id, dest,
                                 cancel_event=ChangeVerifiedFile())
        self.assertEqual(len(changed), 1, result.errors)
        self.assertFalse(result.ok)
        self.assertEqual(result.restored, 0)
        self.assertFalse(os.path.exists(os.path.join(dest, manifest.files[0].rel_path)))
        self._assert_intact(manifest)

    def test_restore_cancel_after_first_chunk(self):
        from backup_store import OBJECT_CHUNK

        _write(self.source, "big.bin", "x" * (2 * OBJECT_CHUNK))
        manifest, dest = self._restore_fixture()
        manifest.files.sort(key=lambda e: e.rel_path != "big.bin")
        observed = []

        class CancelDuringWrite:
            def is_set(self):
                if os.path.isdir(dest) and not observed:
                    for name in os.listdir(dest):
                        if name.endswith(".restoring"):
                            size = os.path.getsize(os.path.join(dest, name))
                            if size:
                                observed.append(size)
                return bool(observed)

        with patch("backup_service.load_manifest", return_value=manifest):
            result = restore_version(self.vault, manifest.version_id, dest,
                                     cancel_event=CancelDuringWrite())
        self.assertEqual(observed, [OBJECT_CHUNK])
        self.assertTrue(result.cancelled)
        self.assertFalse(result.ok)
        self.assertEqual(result.restored_paths, [])
        self.assertEqual(os.listdir(dest), [])
        self._assert_intact(manifest)

    def test_restore_reports_retained_temp_after_link(self):
        manifest, dest = self._restore_fixture()
        with patch("executor._rename_no_replace", return_value=("unsupported", "")), \
                patch("executor._unlink_if_ours"):
            result = restore_version(self.vault, manifest.version_id, dest)
        self.assertFalse(result.ok)
        self.assertIn("保留", " ".join(result.errors))
        first = manifest.files[0]
        self.assertEqual(result.restored_paths, [first.rel_path])
        self.assertEqual(result.restored, 1)
        self.assertEqual(_sha(os.path.join(dest, first.rel_path)), first.sha256)
        self.assertEqual(len(os.listdir(os.path.join(dest, "docs"))), 2)
        self._assert_intact(manifest)

    def test_cancel_restore_removes_partial_temp(self):
        _write(self.source, "big.bin", "x" * (256 * 1024))
        report = run_backup(self.source, self.vault)
        self.assertTrue(report.recoverable, report.errors)
        dest = os.path.join(self.tmp, "restore_cancel")
        os.makedirs(dest)
        cancel = threading.Event()

        def progress(_index, _total, rel):
            if rel.endswith("big.bin"):
                cancel.set()

        restored = restore_version(
            self.vault, report.version_id, dest,
            cancel_event=cancel, progress_cb=progress)
        self.assertFalse(restored.ok)
        names = []
        for dirpath, _, filenames in os.walk(dest):
            names.extend(filenames)
        self.assertFalse(any(name.endswith(".restoring") for name in names))

    @unittest.skipUnless(
        symlinks_supported(),
        "该用例验证「目录链接被排除」；Windows 无符号链接权限时 junction "
        "不算链接（产品不识别为 link），用例不适用")
    def test_preview_records_skipped_directories(self):
        os.makedirs(os.path.join(self.source, "empty"))
        _write(self.source, ".git/config", "git\n")
        outside = os.path.join(self.tmp, "link-target")
        os.makedirs(outside)
        _write(outside, "secret.txt", "不要跟进去\n")
        # Windows 没有符号链接权限时用 junction，同样是非实体目录链接。
        make_dir_link(outside, os.path.join(self.source, "linkdir"))
        preview = preview_backup(self.source, self.vault)
        reasons = {item["path"]: item["reason"] for item in preview.exclusions}
        self.assertIn("empty", reasons)
        self.assertIn(".git", reasons)
        self.assertIn("linkdir", reasons)
        vault = os.path.join(self.tmp, "vault-skip")
        backed = run_backup(self.source, vault)
        manifest = load_manifest(vault_paths(vault), backed.version_id)
        rels = {entry.rel_path for entry in manifest.files}
        self.assertNotIn("linkdir/secret.txt", rels)
        self.assertNotIn(".git/config", rels)

    def test_undo_database_failure_is_not_complete(self):
        from executor import execute_plan, undo_latest_batch
        from planner import DEFAULT_COURSE_RULES, MODE_BY_COURSE_THEN_TYPE, generate_plan
        from scanner import scan_directory
        from storage import Storage

        root = os.path.join(self.tmp, "undo_root")
        _write(root, "高数作业.txt", "高等数学 极限 作业\n")
        plan = generate_plan(
            scan_directory(root), MODE_BY_COURSE_THEN_TYPE, DEFAULT_COURSE_RULES)
        for item in plan.items:
            item.selected = True
        storage = Storage(root)
        self.addCleanup(storage.close)
        executed = execute_plan(plan, storage)
        self.assertEqual(executed.moved, 1)
        real_bulk = storage.update_actions_bulk

        def fail_undo(batch_id, updates, commit=True):
            for _index, status, _error in updates:
                if status == "undone":
                    raise RuntimeError("模拟写库失败")
            return real_bulk(batch_id, updates, commit=commit)

        storage.update_actions_bulk = fail_undo
        undone = undo_latest_batch(storage)
        self.assertGreater(undone.restored, 0)
        self.assertGreater(undone.errors, 0)
        self.assertFalse(undone.is_complete)
        self.assertNotIn("完整撤销", undone.summary())


if __name__ == "__main__":
    unittest.main()