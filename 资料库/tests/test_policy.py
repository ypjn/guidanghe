import os
import pathlib
import shutil
import subprocess
import tempfile
import unittest
from unittest import mock

from 资料库.policy import archive_allowed, archive_root_allowed


class PolicyTests(unittest.TestCase):
    def setUp(self) -> None:
        self._dir = tempfile.mkdtemp()
        self.tmp = pathlib.Path(self._dir)

    def tearDown(self) -> None:
        shutil.rmtree(self._dir, ignore_errors=True)

    def test_only_regular_files_inside_the_archive_root(self) -> None:
        root = self.tmp / "空间"
        outside = self.tmp / "外面"
        root.mkdir()
        outside.mkdir()
        inside = root / "笔记.txt"
        inside.write_text("a", encoding="utf-8")
        leaked = outside / "系统.txt"
        leaked.write_text("secret", encoding="utf-8")
        link = root / "逃逸.txt"
        try:
            link.symlink_to(leaked)
        except OSError as exc:
            if getattr(exc, "winerror", None) != 1314:
                raise
            with mock.patch("资料库.policy.os.path.islink", side_effect=lambda p: os.path.normcase(p) == os.path.normcase(str(link))):
                self.assertFalse(
                    archive_allowed(str(link), str(root), protected=False, organize_busy=False))
        else:
            self.assertFalse(archive_allowed(str(link), str(root), protected=False, organize_busy=False))
        self.assertTrue(archive_allowed(str(inside), str(root), protected=False, organize_busy=False))
        self.assertFalse(archive_allowed(str(leaked), str(root), protected=False, organize_busy=False))
        self.assertFalse(archive_allowed(str(inside), str(root), protected=True, organize_busy=False))
        self.assertFalse(archive_allowed(str(inside), str(root), protected=False, organize_busy=True))
        self.assertFalse(archive_allowed(str(root), str(root), protected=False, organize_busy=False))

    def test_protected_prefix_blocks_the_file_when_the_flag_is_false(self) -> None:
        root = self.tmp / "空间"
        root.mkdir()
        guarded = root / "手册"
        nested = guarded / "子"
        nested.mkdir(parents=True)
        inside = guarded / "笔记.txt"
        deep = nested / "深.txt"
        sibling = root / "手册说明.txt"
        other = root / "其他.txt"
        for path in (inside, deep, sibling, other):
            path.write_text("a", encoding="utf-8")
        prefixes = [str(guarded)]
        self.assertFalse(archive_allowed(
            str(inside), str(root), protected=False, organize_busy=False,
            protected_prefixes=prefixes))
        self.assertFalse(archive_allowed(
            str(deep), str(root), protected=False, organize_busy=False,
            protected_prefixes=["手册"]))
        self.assertTrue(archive_allowed(
            str(sibling), str(root), protected=False, organize_busy=False,
            protected_prefixes=prefixes))
        self.assertTrue(archive_allowed(
            str(other), str(root), protected=False, organize_busy=False,
            protected_prefixes=prefixes))

    def test_drive_root_and_home_cannot_be_archive_roots(self) -> None:
        home = os.path.realpath(os.path.expanduser("~"))
        self.assertFalse(archive_root_allowed(home))
        if os.name == "nt":
            drive = os.path.splitdrive(self._dir)[0] + "\\"
            self.assertFalse(archive_root_allowed(drive))
        else:
            self.assertFalse(archive_root_allowed("/"))
        root = self.tmp / "空间"
        root.mkdir()
        self.assertTrue(archive_root_allowed(str(root)))

    @unittest.skipUnless(os.name == "nt", "Windows junction")
    def test_junction_escape_is_not_allowed(self) -> None:
        root = self.tmp / "空间"
        outside = self.tmp / "外面"
        root.mkdir()
        outside.mkdir()
        leaked = outside / "系统.txt"
        leaked.write_text("secret", encoding="utf-8")
        junction = root / "逃逸"
        created = subprocess.run(
            ["cmd", "/c", "mklink", "/J", str(junction), str(outside)],
            capture_output=True,
            text=True,
            check=False,
        )
        if created.returncode != 0 or not junction.exists():
            self.skipTest(created.stderr.strip() or "junction create failed")
        target = junction / "系统.txt"
        self.assertTrue(target.is_file())
        self.assertFalse(
            archive_allowed(str(target), str(root), protected=False, organize_busy=False))
