"""热度候选和确认次数。

运行：
  python3 -m unittest tests.test_library_heat -v
"""

from __future__ import annotations

import os
import shutil
import sys
import tempfile
import unittest
from datetime import datetime, timedelta

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

SRC = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
REPO = os.path.dirname(SRC)
if SRC not in sys.path:
    sys.path.insert(0, SRC)
if REPO not in sys.path:
    sys.path.insert(0, REPO)


class HeatTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="archivebox_heat_")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        os.environ["ARCHIVEBOX_INDEX_DB"] = os.path.join(self.tmp, "index.db")
        os.environ["ARCHIVEBOX_APP_DIR"] = os.path.join(self.tmp, "appdata")
        os.environ["ARCHIVEBOX_RECENT_FILE"] = os.path.join(self.tmp, "recent.json")
        self.servers = []

    def tearDown(self):
        for httpd in self.servers:
            httpd.shutdown()
            httpd.server_close()
        os.environ.pop("ARCHIVEBOX_INDEX_DB", None)
        os.environ.pop("ARCHIVEBOX_APP_DIR", None)
        os.environ.pop("ARCHIVEBOX_RECENT_FILE", None)

    def test_size_idle_and_flags_all_have_to_pass(self):
        from library_heat import MIN_BYTES, HeatFile, is_candidate

        now = datetime(2026, 11, 29, 22, 0, 0)
        old = now - timedelta(days=30, seconds=1)
        exact = now - timedelta(days=30)
        base = dict(pinned=False, organize_busy=False, allowed=True, server_verified=True)
        big = HeatFile("大.bin", MIN_BYTES + 1, "n-big")
        self.assertTrue(is_candidate(big, now=now, opened_at=None, **base))
        self.assertTrue(is_candidate(big, now=now, opened_at=old, **base))
        self.assertFalse(is_candidate(
            HeatFile("界.bin", MIN_BYTES, "n-eq"), now=now, opened_at=None, **base))
        self.assertFalse(is_candidate(big, now=now, opened_at=exact, **base))
        self.assertFalse(is_candidate(
            big, now=now, opened_at=old, pinned=True,
            organize_busy=False, allowed=True, server_verified=True))
        self.assertFalse(is_candidate(
            big, now=now, opened_at=old, pinned=False,
            organize_busy=True, allowed=True, server_verified=True))
        self.assertFalse(is_candidate(
            big, now=now, opened_at=old, pinned=False,
            organize_busy=False, allowed=False, server_verified=True))
        self.assertFalse(is_candidate(
            big, now=now, opened_at=old, pinned=False,
            organize_busy=False, allowed=True, server_verified=False))

    def test_low_space_orders_largest_without_lowering_the_floor(self):
        from library_heat import FREE_BYTES, MIN_BYTES, HeatFile, is_candidate, order_candidates

        small = HeatFile("小.bin", 100, "n-small")
        medium = HeatFile("中.bin", MIN_BYTES + 10, "n-mid")
        large = HeatFile("大.bin", MIN_BYTES + 20, "n-large")
        self.assertEqual(
            [item.path for item in order_candidates([medium, large], FREE_BYTES - 1)],
            ["大.bin", "中.bin"])
        self.assertEqual(
            [item.path for item in order_candidates([medium, large], FREE_BYTES)],
            ["中.bin", "大.bin"])
        self.assertFalse(is_candidate(
            small, now=datetime(2026, 11, 29), opened_at=None,
            pinned=False, organize_busy=False, allowed=True, server_verified=True))

    def test_server_hash_and_pin_decide_the_candidate(self):
        import socket
        from pathlib import Path

        from library_heat import latest_open, server_content_verified
        from library_state import is_pinned, pin_node, record_open, unpin_node
        from 资料库.client import LibraryClient
        from 资料库.directory import directory_node_id

        root = os.path.join(self.tmp, "空间")
        os.makedirs(root)
        path = os.path.join(root, "笔记.txt")
        Path(path).write_bytes(b"hello-heat")
        node_id = directory_node_id("笔记.txt")
        client = self._library()
        client.upload_file(path, node_id=node_id)
        self.assertTrue(server_content_verified(client, path, node_id))
        held = socket.socket()
        held.bind(("127.0.0.1", 0))
        port = held.getsockname()[1]
        held.close()
        offline = LibraryClient(f"http://127.0.0.1:{port}", "a" * 32)
        self.assertFalse(server_content_verified(offline, path, node_id))
        Path(path).write_bytes(Path(path).read_bytes() + b"x")
        self.assertFalse(server_content_verified(client, path, node_id))
        self.assertEqual(Path(path).read_bytes()[-1:], b"x")
        self.assertFalse(is_pinned(node_id))
        pin_node(node_id)
        self.assertTrue(is_pinned(node_id))
        unpin_node(node_id)
        self.assertFalse(is_pinned(node_id))
        record_open(node_id, "2026-10-01T00:00:00")
        record_open(node_id, "2026-11-01T00:00:00")
        self.assertEqual(latest_open(node_id), datetime(2026, 11, 1, 0, 0, 0))

    def test_confirmation_count_gates_the_auto_switch(self):
        from library_heat import (
            needs_confirmation,
            record_confirmed_archive,
            set_auto_archive,
            show_auto_switch,
            space_heat,
        )

        self.assertEqual(space_heat("sp").confirmations, 0)
        self.assertFalse(space_heat("sp").auto_archive)
        self.assertTrue(needs_confirmation(space_heat("sp")))
        self.assertFalse(show_auto_switch(space_heat("sp")))
        for _ in range(29):
            record_confirmed_archive("sp")
        self.assertEqual(space_heat("sp").confirmations, 29)
        self.assertFalse(set_auto_archive("sp", True).auto_archive)
        self.assertTrue(needs_confirmation(space_heat("sp")))
        record_confirmed_archive("sp")
        self.assertTrue(show_auto_switch(space_heat("sp")))
        self.assertFalse(space_heat("sp").auto_archive)
        self.assertTrue(needs_confirmation(space_heat("sp")))
        enabled = set_auto_archive("sp", True)
        self.assertTrue(enabled.auto_archive)
        self.assertFalse(needs_confirmation(enabled))
        self.assertEqual(space_heat("other").confirmations, 0)

    def test_decline_keeps_the_file_and_the_count(self):
        from pathlib import Path

        from library_heat import (
            FREE_BYTES,
            MIN_BYTES,
            archive_confirm_lines,
            archive_with_confirmation,
            space_heat,
        )
        from 资料库.directory import directory_node_id

        root = os.path.join(self.tmp, "空间")
        os.makedirs(root)
        path = os.path.join(root, "大文件.txt")
        Path(path).write_bytes(b"a" * (MIN_BYTES + 1))
        client = self._library()
        client.upload_file(path, node_id=directory_node_id("大文件.txt"))
        asked = []

        def ask(paths):
            asked.append(paths)
            self.assertIn("确认后本地正文才会离开这台电脑", archive_confirm_lines(paths))
            return False

        done = archive_with_confirmation(
            [path], root=root, space_id="sp", store=None, client=client,
            now=datetime(2026, 11, 29, 22, 0, 0), ask=ask, free_bytes=FREE_BYTES)
        self.assertEqual(done, [])
        self.assertEqual(asked, [[path]])
        self.assertTrue(os.path.exists(path))
        self.assertEqual(space_heat("sp").confirmations, 0)

    def test_auto_archive_skips_the_question_only_after_thirty(self):
        from library_heat import (
            FREE_BYTES,
            archive_with_confirmation,
            record_confirmed_archive,
            set_auto_archive,
            space_heat,
        )
        from 资料库.directory import directory_node_id

        root, spec, store, path = self._indexed_large("大文件.txt")
        for _ in range(30):
            record_confirmed_archive(spec.space_id)
        set_auto_archive(spec.space_id, True)
        client = self._library()
        client.upload_file(path, node_id=directory_node_id("大文件.txt"))
        now = datetime(2026, 12, 31)

        def ask(_paths):
            raise AssertionError("自动执行不应再询问")

        done = archive_with_confirmation(
            [path], root=root, space_id=spec.space_id, store=store, client=client,
            now=now, ask=ask, free_bytes=FREE_BYTES)
        self.assertEqual(done, [path])
        self.assertFalse(os.path.exists(path))
        self.assertEqual(space_heat(spec.space_id).confirmations, 31)

        other_root, other, other_path = self._indexed_large_on(store, "另一个.txt")
        client.upload_file(other_path, node_id=directory_node_id("另一个.txt"))
        asked = []

        def ask_other(paths):
            asked.append(paths)
            return False

        done_other = archive_with_confirmation(
            [other_path], root=other_root, space_id=other.space_id, store=store,
            client=client, now=now, ask=ask_other, free_bytes=FREE_BYTES)
        self.assertEqual(asked, [[other_path]])
        self.assertEqual(done_other, [])
        self.assertTrue(os.path.exists(other_path))
        self.assertEqual(space_heat(other.space_id).confirmations, 0)

    def _indexed_large(self, name: str):
        from index_store import IndexStore

        store = IndexStore(os.environ["ARCHIVEBOX_INDEX_DB"])
        self.addCleanup(store.close)
        root, spec, path = self._indexed_large_on(store, name)
        return root, spec, store, path

    def _indexed_large_on(self, store, name: str):
        from index_service import register_space, update_space
        from library_heat import MIN_BYTES

        root = os.path.join(self.tmp, "空间-" + name)
        os.makedirs(root)
        path = os.path.join(root, name)
        with open(path, "wb") as handle:
            handle.write(b"a" * (MIN_BYTES + 1))
        spec = register_space(root, name, store=store)
        report = update_space(spec.space_id, store=store, read_content=True)
        self.assertTrue(report.completed, report.errors)
        return root, spec, path

    def _library(self, faults=None):
        import json
        import urllib.request

        from 资料库.client import LibraryClient
        from 资料库.server import make_server

        httpd = make_server(os.path.join(self.tmp, f"库{len(self.servers)}"), faults=faults)
        self.servers.append(httpd)
        port = httpd.server_address[1]
        request = urllib.request.Request(
            f"http://127.0.0.1:{port}/devices",
            data=json.dumps({"name": "mac"}).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(request, timeout=3) as response:
            device_id = json.loads(response.read().decode("utf-8"))["device_id"]
        return LibraryClient(f"http://127.0.0.1:{port}", device_id)
