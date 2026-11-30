import hashlib
import json
import pathlib
import shutil
import socket
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request

from 资料库.server import Faults, listen_host_allowed, main, make_server


def _request(port: int, method: str, path: str, body: bytes | None = None, headers: dict | None = None):
    data = body
    all_headers = dict(headers or {})
    if data is not None and "Content-Type" not in all_headers:
        all_headers["Content-Type"] = "application/json; charset=utf-8"
    request = urllib.request.Request(
        f"http://127.0.0.1:{port}{path}",
        data=data,
        headers=all_headers,
        method=method,
    )
    try:
        with urllib.request.urlopen(request, timeout=8) as response:
            return response.status, response.read()
    except urllib.error.HTTPError as exc:
        try:
            return exc.code, exc.read()
        finally:
            exc.close()


def _json(port: int, method: str, path: str, payload: dict | None = None):
    body = None if payload is None else json.dumps(payload).encode("utf-8")
    status, raw = _request(port, method, path, body)
    return status, json.loads(raw.decode("utf-8")) if raw else {}


class HttpTests(unittest.TestCase):
    def setUp(self) -> None:
        self._dir = tempfile.mkdtemp()
        self.tmp = pathlib.Path(self._dir)
        self.servers = []

    def tearDown(self) -> None:
        for httpd in self.servers:
            httpd.shutdown()
            httpd.server_close()
        shutil.rmtree(self._dir, ignore_errors=True)

    def _start(self, faults: Faults | None = None):
        httpd = make_server(str(self.tmp), faults=faults)
        self.servers.append(httpd)
        return httpd

    def test_listen_host_rules(self) -> None:
        self.assertFalse(listen_host_allowed("0.0.0.0", {}))
        self.assertTrue(listen_host_allowed("0.0.0.0", {"LIBRARY_ALLOW_ANY_HOST": "1"}))
        self.assertFalse(listen_host_allowed("::", {}))
        self.assertTrue(listen_host_allowed("127.0.0.1", {}))
        self.assertTrue(listen_host_allowed("192.168.1.10", {}))
        self.assertTrue(listen_host_allowed("100.64.0.1", {}))
        self.assertFalse(listen_host_allowed("guidanghe-library", {}))
        self.assertFalse(listen_host_allowed("", {}))

    def test_main_rejects_wildcard_without_creating_catalog(self) -> None:
        self.assertEqual(main(["--host", "0.0.0.0", "--data", str(self.tmp)]), 2)
        self.assertFalse((self.tmp / "catalog.sqlite").exists())

    def test_put_rejects_hash_mismatch_and_crash_before_publish(self) -> None:
        httpd = self._start()
        port = httpd.server_address[1]
        digest = hashlib.sha256(b"abc").hexdigest()
        status, _body = _request(port, "PUT", f"/blocks/{digest}", b"zzz", {"Content-Type": "application/octet-stream"})
        self.assertEqual(status, 400)
        self.assertFalse(httpd.store.has(digest))
        httpd.faults.crash_before_publish = True
        status, _body = _request(port, "PUT", f"/blocks/{digest}", b"abc", {"Content-Type": "application/octet-stream"})
        self.assertEqual(status, 500)
        self.assertFalse(httpd.store.has(digest))

    def test_failed_put_does_not_publish(self) -> None:
        faults = Faults(fail_puts=1)
        httpd = self._start(faults)
        port = httpd.server_address[1]
        digest = hashlib.sha256(b"abc").hexdigest()
        with self.assertRaises(Exception):
            _request(port, "PUT", f"/blocks/{digest}", b"abc", {"Content-Type": "application/octet-stream"})
        self.assertFalse(httpd.store.has(digest))

    def test_node_requires_blocks_and_a_registered_device(self) -> None:
        httpd = self._start()
        port = httpd.server_address[1]
        digest = "ab" * 32
        status, body = _json(
            port,
            "POST",
            "/nodes",
            {
                "device_id": "missing",
                "node_id": "n1",
                "parent_id": "",
                "name": "a.txt",
                "size": 3,
                "mtime_ns": 1,
                "whole_sha256": "a" * 64,
                "blocks": [{"digest": digest, "size": 3}],
            },
        )
        self.assertEqual(status, 409)
        self.assertEqual(body["missing"], [digest])
        self.assertEqual(httpd.catalog.changes_since(0), [])
        status, _body = _request(
            port,
            "PUT",
            f"/blocks/{digest}",
            b"abc",
            {"Content-Type": "application/octet-stream"},
        )
        self.assertIn(status, (201, 400))
        real = hashlib.sha256(b"abc").hexdigest()
        status, _body = _request(port, "PUT", f"/blocks/{real}", b"abc", {"Content-Type": "application/octet-stream"})
        self.assertEqual(status, 201)
        status, _body = _json(
            port,
            "POST",
            "/nodes",
            {
                "device_id": "missing",
                "node_id": "n1",
                "parent_id": "",
                "name": "a.txt",
                "size": 3,
                "mtime_ns": 1,
                "whole_sha256": real,
                "blocks": [{"digest": real, "size": 3}],
            },
        )
        self.assertEqual(status, 400)
        self.assertEqual(httpd.catalog.changes_since(0), [])

    def test_startup_ingests_inbox_and_records_cold_placement(self) -> None:
        inbox = self.tmp / "inbox"
        inbox.mkdir()
        (inbox / "a.txt").write_bytes(b"hello")
        httpd = self._start()
        port = httpd.server_address[1]
        status, body = _json(port, "GET", "/changes?since=0")
        self.assertEqual(status, 200)
        self.assertEqual(len(body["revisions"]), 1)
        self.assertEqual(body["revisions"][0]["op"], "upsert")
        node_id = body["revisions"][0]["node_id"]
        device_status, device = _json(port, "POST", "/devices", {"name": "mac"})
        self.assertEqual(device_status, 200)
        self.assertEqual(len(device["device_id"]), 32)
        status, _body = _json(
            port,
            "POST",
            "/placements",
            {"device_id": device["device_id"], "node_id": node_id, "state": "cold"},
        )
        self.assertEqual(status, 200)
        status, later = _json(port, "GET", "/changes?since=0")
        placement = next(item for item in later["revisions"] if item["op"] == "placement")
        self.assertEqual(placement["payload"]["state"], "cold")

    def test_wait_returns_when_a_revision_arrives(self) -> None:
        httpd = self._start()
        port = httpd.server_address[1]
        digest = hashlib.sha256(b"abc").hexdigest()
        self.assertEqual(_request(port, "PUT", f"/blocks/{digest}", b"abc", {"Content-Type": "application/octet-stream"})[0], 201)
        status, device = _json(port, "POST", "/devices", {"name": "mac"})
        self.assertEqual(status, 200)
        found: list[dict] = []

        def wait() -> None:
            status_code, body = _json(port, "GET", "/changes?since=0&wait=5")
            found.append({"status": status_code, "body": body, "at": time.monotonic()})

        started = time.monotonic()
        thread = threading.Thread(target=wait)
        thread.start()
        time.sleep(0.3)
        status, _body = _json(
            port,
            "POST",
            "/nodes",
            {
                "device_id": device["device_id"],
                "node_id": "n-wait",
                "parent_id": "",
                "name": "a.txt",
                "size": 3,
                "mtime_ns": 1,
                "whole_sha256": digest,
                "blocks": [{"digest": digest, "size": 3}],
            },
        )
        self.assertEqual(status, 200)
        thread.join(6)
        self.assertEqual(found[0]["status"], 200)
        self.assertLess(found[0]["at"] - started, 5)
        self.assertTrue(any(item["rev"] >= 1 for item in found[0]["body"]["revisions"]))

    def test_digest_cannot_escape_the_data_directory(self) -> None:
        httpd = self._start()
        port = httpd.server_address[1]
        for method in ("PUT", "GET"):
            status = _raw(port, method, "/blocks/../etc", b"abc" if method == "PUT" else b"")
            self.assertEqual(status, 400)
        self.assertFalse((self.tmp / "etc").exists())
        self.assertFalse((self.tmp.parent / "etc").exists())


def _raw(port: int, method: str, path: str, body: bytes) -> int:
    with socket.create_connection(("127.0.0.1", port), timeout=3) as sock:
        head = (
            f"{method} {path} HTTP/1.1\r\n"
            f"Host: 127.0.0.1\r\n"
            f"Content-Length: {len(body)}\r\n"
            "Connection: close\r\n\r\n"
        )
        sock.sendall(head.encode("ascii") + body)
        data = b""
        while True:
            chunk = sock.recv(4096)
            if not chunk:
                break
            data += chunk
    return int(data.split(b" ", 2)[1])
