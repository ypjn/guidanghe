import pathlib
import shutil
import tempfile
import threading
import unittest

from 资料库.blocks import LibraryError
from 资料库.catalog import Catalog


class CatalogTests(unittest.TestCase):
    def setUp(self) -> None:
        self._dir = tempfile.mkdtemp()
        self.tmp = pathlib.Path(self._dir)
        self._catalogs: list[Catalog] = []

    def tearDown(self) -> None:
        for cat in self._catalogs:
            cat.close()
        shutil.rmtree(self._dir, ignore_errors=True)

    def _catalog(self) -> Catalog:
        cat = Catalog(str(self.tmp / "catalog.sqlite"))
        self._catalogs.append(cat)
        return cat

    def test_rename_keeps_identity_and_conflict_keeps_both(self) -> None:
        cat = self._catalog()
        cat.ensure_device("device-a", "a")
        cat.ensure_device("device-b", "b")
        blocks = (("aa" * 32, 3),)
        first = cat.commit_file(
            device_id="device-a",
            node_id="n1",
            parent_id="",
            name="a.txt",
            size=3,
            mtime_ns=1,
            whole_sha256="a" * 64,
            blocks=blocks,
            mode="client",
        )
        again = cat.commit_file(
            device_id="device-a",
            node_id="n1",
            parent_id="",
            name="a.txt",
            size=3,
            mtime_ns=1,
            whole_sha256="a" * 64,
            blocks=blocks,
            mode="client",
        )
        self.assertFalse(again.created)
        renamed = cat.commit_meta(node_id="n1", name="b.txt")
        self.assertEqual(cat.node("n1")["content_id"], "a" * 64)
        self.assertEqual(cat.node("n1")["name"], "b.txt")
        second = cat.commit_file(
            device_id="device-b",
            node_id="n1",
            parent_id="",
            name="b.txt",
            size=3,
            mtime_ns=9,
            whole_sha256="b" * 64,
            blocks=(("bb" * 32, 3),),
            mode="client",
        )
        self.assertTrue(second.conflict)
        self.assertEqual(cat.node("n1")["content_id"], "a" * 64)
        conflict = next(item for item in cat.changes_since(0) if item.op == "conflict")
        self.assertEqual(conflict.payload, {"incumbent": "a" * 64, "incoming": "b" * 64})
        self.assertIsNotNone(cat.content("b" * 64))
        chosen = cat.choose(node_id="n1", content_id="b" * 64)
        self.assertEqual(cat.node("n1")["content_id"], "b" * 64)
        self.assertIsNotNone(cat.content("a" * 64))
        ops = [item.op for item in cat.changes_since(0)]
        self.assertEqual(ops, ["upsert", "upsert", "conflict", "choose"])
        self.assertGreater(chosen.rev, renamed.rev)
        self.assertGreater(first.rev, 0)

    def test_same_bytes_share_one_content_row(self) -> None:
        cat = self._catalog()
        cat.ensure_device("device-a", "a")
        blocks = (("aa" * 32, 3),)
        for node_id in ("n1", "n2"):
            cat.commit_file(
                device_id="device-a",
                node_id=node_id,
                parent_id="",
                name=node_id + ".txt",
                size=3,
                mtime_ns=1,
                whole_sha256="a" * 64,
                blocks=blocks,
                mode="client",
            )
        self.assertEqual(cat.content("a" * 64)["blocks"], [{"digest": "aa" * 32, "size": 3}])

    def test_concurrent_commits_get_distinct_revisions(self) -> None:
        cat = self._catalog()
        cat.ensure_device("device-a", "a")
        errors: list[BaseException] = []

        def commit(index: int) -> None:
            try:
                cat.commit_file(
                    device_id="device-a",
                    node_id=f"n{index}",
                    parent_id="",
                    name=f"{index}.txt",
                    size=1,
                    mtime_ns=1,
                    whole_sha256=str(index) * 64,
                    blocks=((str(index) * 32, 1),),
                    mode="client",
                )
            except BaseException as exc:
                errors.append(exc)

        threads = [threading.Thread(target=commit, args=(index,)) for index in (1, 2)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        self.assertEqual(errors, [])
        self.assertEqual({item.rev for item in cat.changes_since(0)}, {1, 2})

    def test_choose_unknown_content_leaves_node(self) -> None:
        cat = self._catalog()
        cat.ensure_device("device-a", "a")
        cat.commit_file(
            device_id="device-a",
            node_id="n1",
            parent_id="",
            name="a.txt",
            size=3,
            mtime_ns=1,
            whole_sha256="a" * 64,
            blocks=(("aa" * 32, 3),),
            mode="client",
        )
        with self.assertRaises(LibraryError):
            cat.choose(node_id="n1", content_id="c" * 64)
        self.assertEqual(cat.node("n1")["content_id"], "a" * 64)

    def test_unknown_device_is_rejected(self) -> None:
        cat = self._catalog()
        with self.assertRaises(LibraryError):
            cat.commit_file(
                device_id="missing",
                node_id="n1",
                parent_id="",
                name="a.txt",
                size=3,
                mtime_ns=1,
                whole_sha256="a" * 64,
                blocks=(("aa" * 32, 3),),
                mode="client",
            )

    def test_excerpt_is_stored_with_the_content_and_a_change_is_a_revision(self) -> None:
        cat = self._catalog()
        cat.ensure_device("device-a", "a")
        blocks = (("aa" * 32, 3),)
        first_text = [{"position": 1, "location": "全文", "text": "跨设备摘录"}]
        first = cat.commit_file(
            device_id="device-a", node_id="n1", parent_id="", name="a.txt",
            size=3, mtime_ns=1, whole_sha256="a" * 64, blocks=blocks,
            mode="client", excerpt=first_text)
        self.assertEqual(cat.excerpt("a" * 64), first_text)
        self.assertEqual([item.op for item in cat.changes_since(0)], ["upsert"])
        updated = [{"position": 1, "location": "全文", "text": "更新后的摘录"}]
        again = cat.commit_file(
            device_id="device-a", node_id="n1", parent_id="", name="a.txt",
            size=3, mtime_ns=1, whole_sha256="a" * 64, blocks=blocks,
            mode="client", excerpt=updated)
        self.assertEqual(cat.excerpt("a" * 64), updated)
        self.assertEqual(
            [item.op for item in cat.changes_since(first.rev)], ["excerpt"])
        same = cat.commit_file(
            device_id="device-a", node_id="n1", parent_id="", name="a.txt",
            size=3, mtime_ns=1, whole_sha256="a" * 64, blocks=blocks,
            mode="client", excerpt=updated)
        self.assertEqual(same.rev, again.rev)
        self.assertEqual(cat.node("n1")["content_id"], "a" * 64)
        with self.assertRaises(LibraryError):
            cat.commit_file(
                device_id="device-a", node_id="n1", parent_id="", name="a.txt",
                size=3, mtime_ns=1, whole_sha256="a" * 64, blocks=blocks,
                mode="client", excerpt=[{"position": 1, "location": "全文", "text": "y" * 80001}])
        self.assertEqual(cat.excerpt("a" * 64), updated)
