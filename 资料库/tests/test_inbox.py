import hashlib
import os
import pathlib
import shutil
import tempfile
import unittest
import uuid

from 资料库.blocks import BlockStore
from 资料库.catalog import Catalog
from 资料库.inbox import ingest_inbox


class InboxTests(unittest.TestCase):
    def setUp(self) -> None:
        self._dir = tempfile.mkdtemp()
        self.tmp = pathlib.Path(self._dir)

    def tearDown(self) -> None:
        catalog = getattr(self, "catalog", None)
        if catalog is not None:
            catalog.close()
        shutil.rmtree(self._dir, ignore_errors=True)

    def test_stable_drop_is_ingested_once_and_growing_drop_waits(self) -> None:
        data = self.tmp / "data"
        inbox = data / "inbox"
        inbox.mkdir(parents=True)
        ready = inbox / "课件.pdf"
        ready.write_bytes(b"ready")
        cat = Catalog(str(data / "catalog.sqlite"))
        self.catalog = cat
        store = BlockStore(str(data))
        first = ingest_inbox(cat, store, str(inbox))
        second = ingest_inbox(cat, store, str(inbox))
        self.assertEqual(len(first), 1)
        self.assertEqual(second, [])
        node_id = str(uuid.uuid5(uuid.NAMESPACE_URL, "inbox:课件.pdf"))
        self.assertEqual(cat.node(node_id)["content_id"], hashlib.sha256(b"ready").hexdigest())
        ready.write_bytes(b"ready-v2")
        os.utime(ready, (2_000_000_000, 2_000_000_000))
        updated = ingest_inbox(cat, store, str(inbox))
        self.assertEqual(cat.node(node_id)["content_id"], hashlib.sha256(b"ready-v2").hexdigest())
        self.assertEqual(len(updated), 1)
        self.assertIsNotNone(cat.content(hashlib.sha256(b"ready").hexdigest()))
        self.assertTrue(ready.exists())
        growing = inbox / "正在复制.bin"
        growing.write_bytes(b"ab")

        def grow(path: str) -> None:
            if path.endswith("正在复制.bin"):
                with open(path, "ab") as handle:
                    handle.write(b"c")

        self.assertEqual(ingest_inbox(cat, store, str(inbox), after_stat=grow), [])
        self.assertTrue(growing.exists())
