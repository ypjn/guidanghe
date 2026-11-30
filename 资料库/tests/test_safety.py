import hashlib
import pathlib
import shutil
import tempfile
import unittest

from 资料库.hashing import CHUNK_SIZE, WHOLE_FILE_MAX, plan_file
from 资料库.safety import VerifyReport, may_release_local


class SafetyTests(unittest.TestCase):
    def setUp(self) -> None:
        self._dir = tempfile.mkdtemp()
        self.tmp = pathlib.Path(self._dir)

    def tearDown(self) -> None:
        shutil.rmtree(self._dir, ignore_errors=True)

    def test_release_requires_every_check(self) -> None:
        self.assertTrue(may_release_local(VerifyReport(True, True, True, True)))
        for report in (
            VerifyReport(False, True, True, True),
            VerifyReport(True, False, True, True),
            VerifyReport(True, True, False, True),
            VerifyReport(True, True, True, False),
        ):
            self.assertFalse(may_release_local(report))

    def test_small_file_is_one_block_and_large_file_is_chunked(self) -> None:
        small = self.tmp / "small.bin"
        small.write_bytes(b"abc")
        plan = plan_file(str(small))
        self.assertEqual(plan.blocks, ((plan.whole_sha256, 3),))
        self.assertEqual(plan.whole_sha256, hashlib.sha256(b"abc").hexdigest())
        empty = self.tmp / "empty.bin"
        empty.write_bytes(b"")
        empty_plan = plan_file(str(empty))
        empty_hash = "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855"
        self.assertEqual(empty_plan.blocks, ((empty_hash, 0),))
        self.assertEqual(empty_plan.whole_sha256, empty_plan.blocks[0][0])
        big = self.tmp / "big.bin"
        big.write_bytes(b"a" * (WHOLE_FILE_MAX + 1))
        planned = plan_file(str(big))
        self.assertEqual([size for _, size in planned.blocks], [CHUNK_SIZE, CHUNK_SIZE, 1])
        self.assertNotEqual(planned.blocks[0][0], planned.whole_sha256)
