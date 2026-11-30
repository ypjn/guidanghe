import pathlib
import shutil
import tempfile
import unittest

from 资料库.policy import archive_allowed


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
        link.symlink_to(leaked)
        self.assertTrue(archive_allowed(str(inside), str(root), protected=False, organize_busy=False))
        self.assertFalse(archive_allowed(str(leaked), str(root), protected=False, organize_busy=False))
        self.assertFalse(archive_allowed(str(link), str(root), protected=False, organize_busy=False))
        self.assertFalse(archive_allowed(str(inside), str(root), protected=True, organize_busy=False))
        self.assertFalse(archive_allowed(str(inside), str(root), protected=False, organize_busy=True))
        self.assertFalse(archive_allowed(str(root), str(root), protected=False, organize_busy=False))
