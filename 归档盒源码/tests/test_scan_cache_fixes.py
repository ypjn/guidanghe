"""扫描缓存的 Windows 修复回归测试（审核 P2-2、P2-3、P2-4、P2-7）。

只使用临时目录；Windows 专属检查在非 Windows 上跳过。
"""

from __future__ import annotations

import os
import shutil
import sys
import tempfile
import types
import unittest
from unittest import mock

SRC = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, SRC)

import scan_cache  # noqa: E402


def _identity(n: int = 1) -> dict:
    return {"dev": 1, "ino": n, "size": 1, "mtime_ns": 1, "ctime_ns": 1}


class SaveWithOddFilenameTest(unittest.TestCase):
    """P2-2：文件名含孤立代理字符（NTFS 允许）时，缓存写入不能抛异常。"""

    def setUp(self):
        self.root = tempfile.mkdtemp(prefix="scache_fix_")

    def tearDown(self):
        shutil.rmtree(self.root, ignore_errors=True)

    def test_lone_surrogate_key_round_trips(self):
        rel = "坏名字\ud800.txt"
        scan_cache.save(self.root, {rel: scan_cache.entry(_identity(), "abc")})
        files, note = scan_cache.load(self.root)
        self.assertEqual(note, "")
        self.assertIn(rel, files)
        self.assertEqual(files[rel]["sha256"], "abc")

    def test_written_file_keeps_chinese_readable_and_compact(self):
        # P2-4：中文保持原样（不转义为 \uXXXX），体积不会因转义翻倍
        scan_cache.save(self.root, {"中文名.txt": scan_cache.entry(_identity(), text="正文" * 200)})
        path = scan_cache.cache_path(self.root)
        with open(path, "rb") as fh:
            raw = fh.read()
        self.assertIn("中文名.txt".encode("utf-8"), raw)
        self.assertIn("正文" * 10, raw.decode("utf-8"))
        self.assertNotIn(b"\\u", raw)

    def test_odd_filename_file_is_still_loadable_bytes(self):
        scan_cache.save(self.root, {"坏\ud800": scan_cache.entry(_identity())})
        path = scan_cache.cache_path(self.root)
        with open(path, "rb") as fh:
            raw = fh.read()
        # 孤立代理字符以 surrogatepass 的 3 字节形式写入
        self.assertIn("坏".encode("utf-8") + b"\xed\xa0\x80", raw)


class SignedIdTest(unittest.TestCase):
    """P2-4：超过 64 位的文件号折叠为稳定的有符号 64 位值。"""

    def test_small_unsigned_values_keep_double_complement_mapping(self):
        self.assertEqual(scan_cache._signed64(5), 5)
        self.assertEqual(scan_cache._signed64(2 ** 63), -(2 ** 63))
        self.assertEqual(scan_cache._signed64(2 ** 64 - 1), -1)

    def test_oversized_values_fold_into_int64_range_and_are_stable(self):
        big = 2 ** 100 + 12345
        folded = scan_cache._signed64(big)
        self.assertTrue(-(2 ** 63) <= folded < 2 ** 63)
        self.assertEqual(folded, scan_cache._signed64(big))
        self.assertNotEqual(folded, scan_cache._signed64(big + 1))

    def test_negative_values_fold_into_int64_range(self):
        folded = scan_cache._signed64(-7)
        self.assertTrue(-(2 ** 63) <= folded < 2 ** 63)


class ReparseClassificationTest(unittest.TestCase):
    """P2-7：云盘占位符带重解析属性但不是链接，不能被当作链接。"""

    def _fake_lstat(self, attrs, tag):
        def fake(path):
            return types.SimpleNamespace(
                st_mode=0o100644, st_file_attributes=attrs,
                st_reparse_tag=tag, st_size=0, st_mtime_ns=0,
                st_ctime_ns=0, st_dev=0, st_ino=0)
        return fake

    def test_cloud_placeholder_is_not_a_link(self):
        cloud_tag = 0x9000001A  # IO_REPARSE_TAG_CLOUD
        with mock.patch.object(scan_cache.os, "lstat",
                               self._fake_lstat(0x400, cloud_tag)), \
             mock.patch.object(scan_cache.os.path, "islink", return_value=False):
            self.assertFalse(scan_cache._is_link_like("C:\\x\\placeholder.docx"))

    def test_symlink_and_mount_point_are_links(self):
        for tag in (0xA000000C, 0xA0000003):
            with mock.patch.object(scan_cache.os, "lstat",
                                   self._fake_lstat(0x400, tag)), \
                 mock.patch.object(scan_cache.os.path, "islink",
                                   return_value=False):
                self.assertTrue(scan_cache._is_link_like("C:\\x\\link"), hex(tag))

    def test_other_name_surrogate_tags_are_links(self):
        # P3-4：WSL 符号链接等名称代理标签也指向别处，不能只认两种已知标签
        wsl_symlink = 0xA000001D
        with mock.patch.object(scan_cache.os, "lstat",
                               self._fake_lstat(0x400, wsl_symlink)), \
             mock.patch.object(scan_cache.os.path, "islink", return_value=False):
            self.assertTrue(scan_cache._is_link_like("C:\\x\\wsl"))

    def test_missing_tag_is_treated_as_link(self):
        # 读不到标签时保守处理：宁可不写缓存
        def fake(path):
            return types.SimpleNamespace(
                st_mode=0o100644, st_file_attributes=0x400, st_size=0,
                st_mtime_ns=0, st_ctime_ns=0, st_dev=0, st_ino=0)
        with mock.patch.object(scan_cache.os, "lstat", fake), \
             mock.patch.object(scan_cache.os.path, "islink", return_value=False):
            self.assertTrue(scan_cache._is_link_like("C:\\x\\weird"))


@unittest.skipUnless(os.name == "nt", "NTFS 身份检查只在 Windows 上存在")
class FilesystemGateTest(unittest.TestCase):
    """P2-3 / P1-1：扫描缓存只在 NTFS 上复用；索引、搜索等仍用 file_identity，不受限制。"""

    def setUp(self):
        self.root = tempfile.mkdtemp(prefix="scache_fs_")
        self.path = os.path.join(self.root, "a.txt")
        with open(self.path, "w", encoding="utf-8") as fh:
            fh.write("x")

    def tearDown(self):
        shutil.rmtree(self.root, ignore_errors=True)

    def test_cache_identity_refuses_non_ntfs_volume(self):
        with mock.patch.object(scan_cache, "_volume_fs_name", return_value="exFAT"):
            self.assertIsNone(scan_cache.cache_identity(self.path))
        with mock.patch.object(scan_cache, "_volume_fs_name", return_value="ReFS"):
            self.assertIsNone(scan_cache.cache_identity(self.path))

    def test_cache_identity_accepts_ntfs_volume(self):
        with mock.patch.object(scan_cache, "_volume_fs_name", return_value="NTFS"):
            self.assertIsNotNone(scan_cache.cache_identity(self.path))

    def test_file_identity_still_works_on_non_ntfs(self):
        # 回归：索引/搜索依赖 file_identity，非 NTFS 上不能返回 None
        with mock.patch.object(scan_cache, "_volume_fs_name", return_value="exFAT"):
            self.assertIsNotNone(scan_cache.file_identity(self.path))

    def test_real_volume_name_is_detected(self):
        name = scan_cache._volume_fs_name(self.path)
        self.assertTrue(name, "真实卷的文件系统名应可读取")

    def test_real_ntfs_temp_dir_gives_cache_identity(self):
        # 真实验证（非模拟）：临时目录若在 NTFS 上，扫描缓存身份必须可用，否则缓存永远不复用
        if scan_cache._volume_fs_name(self.path) != "NTFS":
            self.skipTest("临时目录不在 NTFS 卷上：未验证真实 NTFS 缓存身份（未测）")
        self.assertIsNotNone(scan_cache.cache_identity(self.path))

    def test_failed_lookup_is_not_cached(self):
        scan_cache._FS_NAME_CACHE.pop("Z:\\", None)
        with mock.patch.object(scan_cache, "_volume_mount_root", return_value="Z:\\"), \
             mock.patch.object(scan_cache, "_kernel32") as k32:
            k32.return_value.GetVolumeInformationW.return_value = 0
            self.assertEqual(scan_cache._volume_fs_name("Z:\\a.txt"), "")
        self.assertNotIn("Z:\\", scan_cache._FS_NAME_CACHE)

    def test_no_volume_root_returns_empty(self):
        with mock.patch.object(scan_cache, "_volume_mount_root", return_value=""):
            self.assertEqual(scan_cache._volume_fs_name(self.path), "")
            self.assertIsNone(scan_cache.cache_identity(self.path))


class CacheIdentityGateTest(unittest.TestCase):
    """跨平台：非 Windows 上 cache_identity 等同 file_identity。"""

    @unittest.skipIf(os.name == "nt", "仅 POSIX 语义")
    def test_posix_cache_identity_matches_file_identity(self):
        root = tempfile.mkdtemp(prefix="scache_posix_")
        try:
            path = os.path.join(root, "a.txt")
            with open(path, "w", encoding="utf-8") as fh:
                fh.write("x")
            self.assertEqual(scan_cache.cache_identity(path),
                             scan_cache.file_identity(path))
        finally:
            shutil.rmtree(root, ignore_errors=True)


class PortableRelTest(unittest.TestCase):
    """P3-2：偏好库的相对路径统一用 /，包括在 POSIX 上读取 Windows 写入的历史数据。"""

    def test_backslashes_are_normalized_on_every_platform(self):
        import preferences
        self.assertEqual(preferences._portable_rel("下载\\笔记.md"), "下载/笔记.md")
        self.assertEqual(preferences._portable_rel("下载/笔记.md"), "下载/笔记.md")
        self.assertEqual(preferences._portable_rel(None), "")


if __name__ == "__main__":
    unittest.main()
