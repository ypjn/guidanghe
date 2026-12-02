import contextlib
import hashlib
import io
import json
import os
import pathlib
import shutil
import socket
import subprocess
import tempfile
import unittest
import uuid

from 资料库.directory import main
from 资料库.endpoint import load_endpoint
from 资料库.server import make_server


class DirectoryTests(unittest.TestCase):
    def setUp(self) -> None:
        self._dir = tempfile.mkdtemp()
        self.tmp = pathlib.Path(self._dir)
        self.servers = []

    def tearDown(self) -> None:
        for httpd in self.servers:
            httpd.shutdown()
            httpd.server_close()
        shutil.rmtree(self._dir, ignore_errors=True)

    def test_init_records_device_and_keeps_the_sample(self) -> None:
        httpd = self._serve()
        root = self.tmp / "归档"
        root.mkdir()
        sample = root / "笔记.txt"
        sample.write_bytes("还在".encode())
        state = self.tmp / "state"
        code, out = self._run(
            [
                "init",
                "--base-url",
                self._base(httpd),
                "--root",
                str(root),
                "--name",
                "linux",
                "--state",
                str(state),
            ]
        )
        self.assertEqual(code, 0)
        self.assertEqual(out, "")
        device = json.loads((state / "device.json").read_text(encoding="utf-8"))
        self.assertRegex(device["device_id"], r"^[0-9a-f]{32}$")
        self.assertEqual(device["name"], "linux")
        self.assertEqual(load_endpoint(str(state / "endpoint.json")), self._base(httpd))
        self.assertEqual(sample.read_bytes(), "还在".encode())

    def test_init_offline_does_not_write_device(self) -> None:
        probe = socket.socket()
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
        probe.close()
        root = self.tmp / "归档"
        root.mkdir()
        (root / "笔记.txt").write_bytes(b"x")
        state = self.tmp / "state"
        code, _out = self._run(
            [
                "init",
                "--base-url",
                f"http://127.0.0.1:{port}",
                "--root",
                str(root),
                "--name",
                "linux",
                "--state",
                str(state),
            ]
        )
        self.assertEqual(code, 3)
        self.assertFalse((state / "device.json").exists())

    def test_upload_keeps_the_file_and_the_node_id(self) -> None:
        httpd = self._serve()
        root, state = self._init(httpd)
        sample = root / "笔记.txt"
        original = "正文".encode()
        sample.write_bytes(original)
        node_id = str(uuid.uuid5(uuid.NAMESPACE_URL, "dir:笔记.txt"))
        code, out = self._run(["upload", "笔记.txt", "--root", str(root), "--state", str(state)])
        self.assertEqual(code, 0)
        self.assertEqual(out, hashlib.sha256(original).hexdigest() + "\n")
        self.assertEqual(sample.read_bytes(), original)
        self.assertEqual(httpd.catalog.node(node_id)["content_id"], out.strip())
        code, again = self._run(["upload", "笔记.txt", "--root", str(root), "--state", str(state)])
        self.assertEqual(code, 0)
        self.assertEqual(again, out)
        self.assertEqual(httpd.catalog.node(node_id)["node_id"], node_id)
        revisions = [item for item in httpd.catalog.changes_since(0) if item.node_id == node_id]
        self.assertEqual(len(revisions), 1)
        self.assertEqual(sample.read_bytes(), original)

    def test_upload_rejects_outside_path_and_symlink(self) -> None:
        httpd = self._serve()
        root, state = self._init(httpd)
        outside = self.tmp / "外面.txt"
        outside.write_bytes(b"secret")
        link = root / "逃逸.txt"
        linked = False
        try:
            link.symlink_to(outside)
            linked = True
        except OSError as exc:
            if getattr(exc, "winerror", None) != 1314:
                raise
        before = httpd.catalog.changes_since(0)
        rejected = [str(outside), "../外面.txt", ""]
        if linked:
            rejected.append("逃逸.txt")
        for rel in rejected:
            code, out = self._run(["upload", rel, "--root", str(root), "--state", str(state)])
            self.assertEqual(code, 2, rel)
            self.assertEqual(out, "")
        self.assertEqual(httpd.catalog.changes_since(0), before)
        self.assertEqual(outside.read_bytes(), b"secret")
        if linked:
            self.assertTrue(link.is_symlink())

    @unittest.skipUnless(os.name == "nt", "Windows junction")
    def test_upload_rejects_junction_escape(self) -> None:
        httpd = self._serve()
        root, state = self._init(httpd)
        outside = self.tmp / "外面"
        outside.mkdir()
        leaked = outside / "系统.txt"
        leaked.write_bytes(b"secret")
        junction = root / "逃逸"
        created = subprocess.run(
            ["cmd", "/c", "mklink", "/J", str(junction), str(outside)],
            capture_output=True,
            text=True,
            check=False,
        )
        if created.returncode != 0 or not junction.exists():
            self.skipTest(created.stderr.strip() or "junction create failed")
        before = httpd.catalog.changes_since(0)
        code, out = self._run(
            ["upload", "逃逸\\系统.txt", "--root", str(root), "--state", str(state)]
        )
        self.assertEqual(code, 2)
        self.assertEqual(out, "")
        self.assertEqual(httpd.catalog.changes_since(0), before)
        self.assertEqual(leaked.read_bytes(), b"secret")
        self.assertTrue(os.path.isdir(junction))

    def test_windows_separators_keep_the_same_node_id(self) -> None:
        from 资料库.directory import _relative_posix, directory_node_id

        self.assertEqual(_relative_posix("子目录\\笔记.txt"), "子目录/笔记.txt")
        self.assertEqual(
            directory_node_id(_relative_posix("子目录\\笔记.txt")),
            directory_node_id("子目录/笔记.txt"),
        )
        httpd = self._serve()
        root, state = self._init(httpd)
        nested = root / "子目录"
        nested.mkdir()
        sample = nested / "笔记.txt"
        original = "正文".encode()
        sample.write_bytes(original)
        node_id = str(uuid.uuid5(uuid.NAMESPACE_URL, "dir:子目录/笔记.txt"))
        code, out = self._run(
            ["upload", "子目录\\笔记.txt", "--root", str(root), "--state", str(state)]
        )
        self.assertEqual(code, 0)
        self.assertEqual(out.strip(), hashlib.sha256(original).hexdigest())
        self.assertEqual(httpd.catalog.node(node_id)["content_id"], out.strip())
        self.assertEqual(httpd.catalog.node(node_id)["name"], "子目录/笔记.txt")
        self.assertEqual(sample.read_bytes(), original)

    def test_fetch_returns_the_same_bytes_and_refuses_a_different_dest(self) -> None:
        httpd = self._serve()
        root, state = self._init(httpd)
        sample = root / "笔记.txt"
        original = "取回".encode()
        sample.write_bytes(original)
        code, _out = self._run(["upload", "笔记.txt", "--root", str(root), "--state", str(state)])
        self.assertEqual(code, 0)
        dest = self.tmp / "取回.txt"
        code, out = self._run(
            ["fetch", "笔记.txt", "--dest", str(dest), "--root", str(root), "--state", str(state)]
        )
        self.assertEqual(code, 0)
        self.assertEqual(out, "")
        self.assertEqual(dest.read_bytes(), original)
        dest.write_bytes("别的".encode())
        code, _out = self._run(
            ["fetch", "笔记.txt", "--dest", str(dest), "--root", str(root), "--state", str(state)]
        )
        self.assertEqual(code, 2)
        self.assertEqual(dest.read_bytes(), "别的".encode())

    def test_status_reports_offline_without_changing_the_sample(self) -> None:
        httpd = self._serve()
        root, state = self._init(httpd)
        sample = root / "笔记.txt"
        original = "不动".encode()
        sample.write_bytes(original)
        code, out = self._run(["status", "--state", str(state)])
        self.assertEqual(code, 0)
        self.assertEqual(out, "通\n")
        httpd.shutdown()
        httpd.server_close()
        code, out = self._run(["status", "--state", str(state)])
        self.assertEqual(code, 3)
        self.assertEqual(out, "不通\n")
        self.assertEqual(sample.read_bytes(), original)

    def _serve(self):
        httpd = make_server(str(self.tmp / "data"))
        self.servers.append(httpd)
        return httpd

    def _base(self, httpd) -> str:
        return f"http://127.0.0.1:{httpd.server_address[1]}"

    def _init(self, httpd) -> tuple[pathlib.Path, pathlib.Path]:
        root = self.tmp / "归档"
        root.mkdir()
        state = self.tmp / "state"
        code, out = self._run(
            [
                "init",
                "--base-url",
                self._base(httpd),
                "--root",
                str(root),
                "--name",
                "linux",
                "--state",
                str(state),
            ]
        )
        self.assertEqual(code, 0, out)
        return root, state

    def _run(self, argv: list[str]) -> tuple[int, str]:
        buffer = io.StringIO()
        with contextlib.redirect_stdout(buffer):
            code = main(argv)
        return code, buffer.getvalue()
