import json
import pathlib
import shutil
import tempfile
import unittest
import urllib.request

from 资料库.client import LibraryClient
from 资料库.server import make_server


class TwoDeviceTests(unittest.TestCase):
    def setUp(self) -> None:
        self._dir = tempfile.mkdtemp()
        self.tmp = pathlib.Path(self._dir)
        self.httpd = None

    def tearDown(self) -> None:
        if self.httpd is not None:
            self.httpd.shutdown()
            self.httpd.server_close()
        shutil.rmtree(self._dir, ignore_errors=True)

    def test_two_devices_round_trip_conflict_and_offline_archive(self) -> None:
        self.httpd = make_server(str(self.tmp / "data"))
        port = self.httpd.server_address[1]
        device_a = _register(port, "mac")
        device_b = _register(port, "linux")
        client_a = LibraryClient(f"http://127.0.0.1:{port}", device_a)
        client_b = LibraryClient(f"http://127.0.0.1:{port}", device_b)
        hello = self.tmp / "hello.txt"
        hello.write_bytes(b"hello")
        uploaded = client_a.upload_file(str(hello), node_id="node-hello")
        self.assertTrue(hello.exists())
        changes = client_b.pull(0)
        self.assertEqual(changes[-1].payload["content_id"], uploaded.content_id)
        copied = self.tmp / "from-b.txt"
        client_b.download_content(uploaded.content_id, str(copied))
        self.assertEqual(copied.read_bytes(), b"hello")
        self.assertTrue(client_a.archive_local(str(hello), node_id="node-hello", index_marked_cold=True))
        self.assertFalse(hello.exists())
        again = self.tmp / "from-b-again.txt"
        client_b.download_content(uploaded.content_id, str(again))
        self.assertEqual(again.read_bytes(), b"hello")

        side_a = self.tmp / "side-a.txt"
        side_b = self.tmp / "side-b.txt"
        side_a.write_bytes(b"version-a")
        side_b.write_bytes(b"version-b")
        first = client_a.upload_file(str(side_a), node_id="node-conflict")
        second = client_b.upload_file(str(side_b), node_id="node-conflict")
        self.assertTrue(second.conflict)
        self.assertEqual(_status(port, f"/contents/{first.content_id}"), 200)
        self.assertEqual(_status(port, f"/contents/{hashlib_of(b'version-b')}"), 200)
        node = _body(port, "/nodes/node-conflict")
        self.assertEqual(node["content_id"], first.content_id)
        choose = _body(
            port,
            "/nodes/node-conflict/choose",
            {"content_id": hashlib_of(b"version-b")},
            method="POST",
        )
        self.assertFalse(choose["conflict"])
        self.assertEqual(_body(port, "/nodes/node-conflict")["content_id"], hashlib_of(b"version-b"))
        self.assertEqual(_status(port, f"/contents/{first.content_id}"), 200)

        self.httpd.shutdown()
        other = self.tmp / "stay.txt"
        other.write_bytes(b"stay")
        self.assertFalse(client_a.archive_local(str(other), node_id="node-stay", index_marked_cold=True))
        self.assertEqual(other.read_bytes(), b"stay")

    def test_dockerfile_uses_the_same_module(self) -> None:
        text = pathlib.Path("资料库/Dockerfile").read_text(encoding="utf-8")
        self.assertIn("LIBRARY_ALLOW_ANY_HOST=1", text)
        self.assertIn("python -m 资料库.server", text)
        self.assertIn("--host 0.0.0.0", text)


def _register(port: int, name: str) -> str:
    return _body(port, "/devices", {"name": name}, method="POST")["device_id"]


def _status(port: int, path: str) -> int:
    request = urllib.request.Request(f"http://127.0.0.1:{port}{path}")
    with urllib.request.urlopen(request, timeout=3) as response:
        response.read()
        return response.status


def _body(port: int, path: str, payload: dict | None = None, method: str = "GET") -> dict:
    data = None if payload is None else json.dumps(payload).encode("utf-8")
    headers = {"Content-Type": "application/json"} if data is not None else {}
    request = urllib.request.Request(
        f"http://127.0.0.1:{port}{path}",
        data=data,
        headers=headers,
        method=method,
    )
    with urllib.request.urlopen(request, timeout=3) as response:
        return json.loads(response.read().decode("utf-8"))


def hashlib_of(data: bytes) -> str:
    import hashlib

    return hashlib.sha256(data).hexdigest()
