import errno
import hashlib
import os
import pathlib
import shutil
import tempfile
import unittest

from 资料库.blocks import BlockStore, DiskFull, LibraryError, published_path


class BlockTests(unittest.TestCase):
    def setUp(self) -> None:
        self._dir = tempfile.mkdtemp()
        self.tmp = pathlib.Path(self._dir)

    def tearDown(self) -> None:
        shutil.rmtree(self._dir, ignore_errors=True)

    def test_publish_is_durable_deduped_and_atomic(self) -> None:
        store = BlockStore(str(self.tmp))
        digest = hashlib.sha256(b"abc").hexdigest()
        self.assertEqual(store.put(digest, b"abc"), "created")
        self.assertEqual(store.put(digest, b"abc"), "exists")
        self.assertEqual(store.get(digest), b"abc")
        self.assertTrue(
            published_path(str(self.tmp), digest).endswith(
                f"/blocks/{digest[:2]}/{digest[2:4]}/{digest}"
            )
        )

    def test_publish_interrupted_leaves_no_block(self) -> None:
        def boom() -> None:
            raise RuntimeError("crash before replace")

        store = BlockStore(str(self.tmp), before_publish=boom)
        digest = hashlib.sha256(b"abc").hexdigest()
        with self.assertRaises(LibraryError):
            store.put(digest, b"abc")
        self.assertFalse(store.has(digest))

    def test_disk_full_leaves_no_block(self) -> None:
        def full(path: str, data: bytes) -> None:
            raise OSError(errno.ENOSPC, "no space")

        store = BlockStore(str(self.tmp), write_all=full)
        digest = hashlib.sha256(b"abc").hexdigest()
        with self.assertRaises(DiskFull):
            store.put(digest, b"abc")
        self.assertFalse(store.has(digest))

    def test_corrupt_published_block_is_not_replaced(self) -> None:
        store = BlockStore(str(self.tmp))
        digest = hashlib.sha256(b"abc").hexdigest()
        path = published_path(str(self.tmp), digest)
        os.makedirs(os.path.dirname(path))
        with open(path, "wb") as handle:
            handle.write(b"garbage")
        with self.assertRaises(LibraryError):
            store.put(digest, b"abc")
        with open(path, "rb") as handle:
            self.assertEqual(handle.read(), b"garbage")
