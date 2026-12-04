import hashlib
import pathlib
import shutil
import tempfile
import unittest

from 资料库.blocks import LibraryError
from 资料库.client import LibraryClient, parse_base_url
from 资料库.server import Faults, make_server


class ClientTests(unittest.TestCase):
    def setUp(self) -> None:
        self._dir = tempfile.mkdtemp()
        self.tmp = pathlib.Path(self._dir)
        self.servers = []

    def tearDown(self) -> None:
        for httpd in self.servers:
            httpd.shutdown()
            httpd.server_close()
        shutil.rmtree(self._dir, ignore_errors=True)

    def _server(self, faults: Faults | None = None):
        httpd = make_server(str(self.tmp / "data"), faults=faults)
        self.servers.append(httpd)
        return httpd

    def _client(self, httpd) -> LibraryClient:
        port = httpd.server_address[1]
        import json
        import urllib.request

        request = urllib.request.Request(
            f"http://127.0.0.1:{port}/devices",
            data=json.dumps({"name": "mac"}).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(request, timeout=3) as response:
            device_id = json.loads(response.read().decode("utf-8"))["device_id"]
        return LibraryClient(f"http://127.0.0.1:{port}", device_id)

    def test_interrupted_upload_retries_missing_blocks_and_keeps_local(self) -> None:
        faults = Faults(fail_puts=1)
        httpd = self._server(faults)
        client = self._client(httpd)
        path = self.tmp / "keep.txt"
        path.write_bytes(b"abc-keep")
        original = path.read_bytes()
        with self.assertRaises(LibraryError):
            client.upload_file(str(path), node_id="n1")
        self.assertEqual(path.read_bytes(), original)
        faults.fail_puts = 0
        result = client.upload_file(str(path), node_id="n1")
        self.assertEqual(path.read_bytes(), original)
        copied = self.tmp / "copied.txt"
        client.download_content(result.content_id, str(copied))
        self.assertEqual(copied.read_bytes(), original)

    def test_download_interrupt_leaves_no_dest(self) -> None:
        faults = Faults()
        httpd = self._server(faults)
        client = self._client(httpd)
        path = self.tmp / "body.txt"
        path.write_bytes(b"hello")
        result = client.upload_file(str(path), node_id="n1")
        faults.fail_gets = 1
        dest = self.tmp / "out.txt"
        with self.assertRaises(LibraryError):
            client.download_content(result.content_id, str(dest))
        self.assertFalse(dest.exists())
        self.assertFalse(pathlib.Path(str(dest) + ".partial").exists())

    def test_download_does_not_overwrite_different_bytes(self) -> None:
        httpd = self._server()
        client = self._client(httpd)
        path = self.tmp / "body.txt"
        path.write_bytes(b"hello")
        result = client.upload_file(str(path), node_id="n1")
        dest = self.tmp / "out.txt"
        dest.write_bytes(b"old")
        with self.assertRaises(LibraryError):
            client.download_content(result.content_id, str(dest))
        self.assertEqual(dest.read_bytes(), b"old")
        dest.write_bytes(b"hello")
        client.download_content(result.content_id, str(dest))
        self.assertEqual(dest.read_bytes(), b"hello")

    def test_download_keeps_existing_partial_and_a_colliding_temp_name(self) -> None:
        import uuid
        from unittest.mock import patch

        httpd = self._server()
        client = self._client(httpd)
        path = self.tmp / "body.txt"
        path.write_bytes(b"hello")
        result = client.upload_file(str(path), node_id="n1")
        dest = self.tmp / "out.txt"
        partial = pathlib.Path(str(dest) + ".partial")
        partial.write_bytes(b"keep-partial")
        fixed = uuid.UUID("12345678123456781234567812345678")
        collided = self.tmp / f".archivebox-{fixed.hex}.partial"
        collided.write_bytes(b"keep-temp")
        values = iter((fixed, uuid.uuid4()))

        def next_uuid():
            return next(values)

        with patch("资料库.client.uuid.uuid4", side_effect=next_uuid):
            client.download_content(result.content_id, str(dest))
        self.assertEqual(dest.read_bytes(), b"hello")
        self.assertEqual(partial.read_bytes(), b"keep-partial")
        self.assertEqual(collided.read_bytes(), b"keep-temp")
        dest.write_bytes(b"old")
        with self.assertRaises(LibraryError):
            client.download_content(result.content_id, str(dest))
        self.assertEqual(dest.read_bytes(), b"old")
        self.assertEqual(partial.read_bytes(), b"keep-partial")
        self.assertEqual(collided.read_bytes(), b"keep-temp")

    def test_two_downloads_do_not_clobber_one_dest(self) -> None:
        httpd = self._server()
        client = self._client(httpd)
        path = self.tmp / "body.txt"
        path.write_bytes(b"hello")
        result = client.upload_file(str(path), node_id="n1")
        dest = self.tmp / "out.txt"
        dest.write_bytes(b"old")
        partial = pathlib.Path(str(dest) + ".partial")
        partial.write_bytes(b"keep")
        with self.assertRaises(LibraryError):
            client.download_content(result.content_id, str(dest))
        with self.assertRaises(LibraryError):
            client.download_content(result.content_id, str(dest))
        self.assertEqual(dest.read_bytes(), b"old")
        self.assertEqual(partial.read_bytes(), b"keep")

    def test_archive_refuses_when_local_hash_changes(self) -> None:
        httpd = self._server()
        client = self._client(httpd)
        path = self.tmp / "body.txt"
        path.write_bytes(b"hello")
        client.upload_file(str(path), node_id="n1")

        def rewrite() -> None:
            path.write_bytes(b"changed")

        self.assertFalse(
            client.archive_local(str(path), node_id="n1", index_marked_cold=True, before_delete=rewrite)
        )
        self.assertEqual(path.read_bytes(), b"changed")

    def test_offline_and_unmarked_index_do_not_delete(self) -> None:
        faults = Faults()
        httpd = self._server(faults)
        client = self._client(httpd)
        path = self.tmp / "body.txt"
        path.write_bytes(b"hello")
        client.upload_file(str(path), node_id="n1")
        self.assertFalse(client.archive_local(str(path), node_id="n1", index_marked_cold=False))
        self.assertTrue(path.exists())
        faults.fail_placements = 1
        self.assertFalse(client.archive_local(str(path), node_id="n1", index_marked_cold=True))
        self.assertEqual(path.read_bytes(), b"hello")
        httpd.shutdown()
        self.assertFalse(client.archive_local(str(path), node_id="n1", index_marked_cold=True))
        self.assertEqual(path.read_bytes(), b"hello")

    def test_disk_full_keeps_local_file(self) -> None:
        httpd = self._server(Faults(disk_full=True))
        client = self._client(httpd)
        path = self.tmp / "body.txt"
        path.write_bytes(b"hello")
        with self.assertRaises(LibraryError):
            client.upload_file(str(path), node_id="n1")
        self.assertEqual(path.read_bytes(), b"hello")
        self.assertEqual(client.pull(0), [])

    def test_parse_base_url(self) -> None:
        self.assertEqual(parse_base_url("http://guidanghe-library:8787"), ("guidanghe-library", 8787))
        for bad in (
            "https://127.0.0.1:8787",
            "http://127.0.0.1",
            "http://127.0.0.1:8787/library",
        ):
            with self.assertRaises(LibraryError):
                parse_base_url(bad)
