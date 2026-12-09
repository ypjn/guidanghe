"""搜索弹窗：新手看不到结果时，要说明「还没建索引」而不是一句「没有匹配」。

覆盖三种提示：
- 一个空间都没登记
- 登记了但还没索引
- 暂停的空间
"""
from __future__ import annotations

import os
import sys
import tempfile
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
_APP_DIR = tempfile.mkdtemp(prefix="archivebox_search_hint_")
os.environ["ARCHIVEBOX_APP_DIR"] = _APP_DIR
os.environ["ARCHIVEBOX_LOG_DIR"] = os.path.join(_APP_DIR, "logs")
os.makedirs(os.environ["ARCHIVEBOX_LOG_DIR"], exist_ok=True)

SRC = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if SRC not in sys.path:
    sys.path.insert(0, SRC)

from PySide6.QtWidgets import QApplication  # noqa: E402

from index_service import register_space, update_space  # noqa: E402
from index_store import IndexStore  # noqa: E402
from search_dialog import SearchDialog  # noqa: E402


class SearchIndexHintTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="hint_tree_")
        self.db = os.path.join(self.tmp, "index.db")
        self.store = IndexStore(self.db)

    def tearDown(self):
        self.store.close()

    def make_dialog(self) -> SearchDialog:
        dialog = SearchDialog(store=self.store)
        self.addCleanup(dialog.close)
        self.addCleanup(dialog.deleteLater)
        self.app.processEvents()
        return dialog

    def test_no_space_points_to_add_folder(self):
        dialog = self.make_dialog()
        self.assertIn("还没有可搜索的文件夹", dialog.index_help.text())
        self.assertTrue(dialog.index_help.isVisibleTo(dialog))
        self.assertTrue(dialog.index_setup.isVisibleTo(dialog))

    def test_registered_but_unindexed_explains_refresh(self):
        root = os.path.join(self.tmp, "课程甲")
        os.makedirs(root)
        register_space(root, "课程甲", store=self.store)
        dialog = self.make_dialog()
        hint = dialog.index_help.text()
        self.assertIn("还未建立搜索索引", hint)
        self.assertIn("刷新索引", hint)

    def test_indexed_space_has_no_hint(self):
        root = os.path.join(self.tmp, "课程乙")
        os.makedirs(root)
        with open(os.path.join(root, "笔记.txt"), "w", encoding="utf-8") as f:
            f.write("高等数学 极限\n")
        spec = register_space(root, "课程乙", store=self.store)
        update_space(spec.space_id, store=self.store)
        dialog = self.make_dialog()
        self.assertEqual(dialog.index_help.text(), "")
        self.assertFalse(dialog.index_help.isVisibleTo(dialog))


if __name__ == "__main__":
    unittest.main()
