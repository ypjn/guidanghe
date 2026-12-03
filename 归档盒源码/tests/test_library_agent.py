"""Mac 放置代理。冷文件的摘录留在现有索引里。

运行：
  python3 -m unittest tests.test_library_agent -v
"""

from __future__ import annotations

import os
import shutil
import sqlite3
import sys
import tempfile
import unittest
from datetime import datetime

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

SRC = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
REPO = os.path.dirname(SRC)
if SRC not in sys.path:
    sys.path.insert(0, SRC)
if REPO not in sys.path:
    sys.path.insert(0, REPO)


def _write(root: str, rel: str, text: str) -> str:
    path = os.path.join(root, rel)
    parent = os.path.dirname(path)
    if parent:
        os.makedirs(parent, exist_ok=True)
    with open(path, "w", encoding="utf-8") as handle:
        handle.write(text)
    return path


class LibraryAgentTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="archivebox_agent_")
        self.db = os.path.join(self.tmp, "index.db")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        os.environ["ARCHIVEBOX_INDEX_DB"] = self.db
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

    def test_v3_database_opens_as_schema_4(self):
        from index_store import IndexStore

        root = os.path.join(self.tmp, "legacy")
        os.makedirs(root)
        legacy = os.path.join(self.tmp, "legacy.db")
        conn = sqlite3.connect(legacy)
        conn.executescript(
            """
            CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
            INSERT INTO meta VALUES ('schema_version', '3');
            CREATE TABLE spaces (
                space_id TEXT PRIMARY KEY,
                root_path TEXT NOT NULL,
                display_name TEXT NOT NULL,
                enabled INTEGER NOT NULL,
                policy_json TEXT NOT NULL,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                generation INTEGER NOT NULL DEFAULT 0,
                last_status TEXT NOT NULL DEFAULT '',
                volume_id TEXT NOT NULL DEFAULT '',
                filesystem TEXT NOT NULL DEFAULT '',
                online INTEGER NOT NULL DEFAULT 1,
                last_indexed_at TEXT NOT NULL DEFAULT ''
            );
            CREATE TABLE files (
                file_id TEXT PRIMARY KEY,
                space_id TEXT NOT NULL,
                rel_path TEXT NOT NULL,
                path_key TEXT NOT NULL,
                name TEXT NOT NULL,
                file_type TEXT NOT NULL,
                size INTEGER NOT NULL,
                mtime_ns INTEGER NOT NULL,
                ctime_ns INTEGER NOT NULL,
                dev INTEGER NOT NULL,
                ino INTEGER NOT NULL,
                content_sha256 TEXT NOT NULL DEFAULT '',
                availability TEXT NOT NULL,
                index_state TEXT NOT NULL,
                parser_version INTEGER NOT NULL DEFAULT 0,
                indexed_at TEXT NOT NULL,
                exclude_reason TEXT NOT NULL DEFAULT '',
                present INTEGER NOT NULL DEFAULT 1,
                UNIQUE(space_id, path_key)
            );
            """
        )
        conn.execute(
            "INSERT INTO spaces VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
            ("sp", root, "旧库", 1, "{}", "2026-11-29T00:00:00", "2026-11-29T00:00:00",
             0, "", "vol", "apfs", 1, ""),
        )
        conn.execute(
            "INSERT INTO files VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            ("file-1", "sp", "note.txt", "note.txt", "note.txt", "文档",
             4, 1, 1, 1, 1, "abc", "online", "content", 1, "2026-11-29T00:00:00", "", 1),
        )
        conn.commit()
        conn.close()
        store = IndexStore(legacy)
        self.addCleanup(store.close)
        version = store.conn.execute(
            "SELECT value FROM meta WHERE key='schema_version'").fetchone()["value"]
        self.assertEqual(version, "4")
        self.assertEqual(store.get_file("sp", "note.txt")["availability"], "online")

    def test_rescan_keeps_cold_excerpt_and_deletes_a_normal_missing_file(self):
        from content_search import search_files
        from index_service import _path_key, register_space, update_space
        from index_store import IndexStore, SearchQuery

        root = os.path.join(self.tmp, "空间")
        os.makedirs(root)
        _write(root, "冷文件.txt", "冷归档摘录还在\n")
        _write(root, "普通.txt", "普通正文\n")
        store = IndexStore(self.db)
        self.addCleanup(store.close)
        spec = register_space(root, "空间", store=store)
        first = update_space(spec.space_id, store=store, read_content=True)
        self.assertTrue(first.completed, first.errors)
        now = datetime.now().isoformat(timespec="seconds")
        store.set_availability(spec.space_id, _path_key("冷文件.txt"), "cold", now)
        os.remove(os.path.join(root, "冷文件.txt"))
        os.remove(os.path.join(root, "普通.txt"))
        report = update_space(spec.space_id, store=store, read_content=True)
        self.assertTrue(report.completed, report.errors)
        cold = store.get_file(spec.space_id, _path_key("冷文件.txt"))
        self.assertEqual(cold["availability"], "cold")
        self.assertEqual(cold["present"], 1)
        hits = search_files(store, SearchQuery(text="冷归档摘录", scope="body")).hits
        self.assertEqual([hit.rel_path for hit in hits], ["冷文件.txt"])
        self.assertEqual(hits[0].availability, "cold")
        gone = store.get_file(spec.space_id, _path_key("普通.txt"))
        self.assertEqual(gone["availability"], "deleted")
        self.assertEqual(gone["present"], 0)

    def test_open_time_is_outside_the_archive_folder(self):
        import pathlib

        from library_state import opens_db_path, opens_for, record_open

        record_open("node-1", "2026-11-29T21:00:00")
        record_open("node-1", "2026-11-29T21:05:00")
        self.assertEqual(
            opens_for("node-1"),
            ["2026-11-29T21:00:00", "2026-11-29T21:05:00"],
        )
        self.assertEqual(
            opens_db_path(),
            os.path.join(os.environ["ARCHIVEBOX_APP_DIR"], "library", "opens.db"),
        )
        self.assertFalse((pathlib.Path(self.tmp) / "空间" / ".organizer").exists())

    def test_changes_wait_10_seconds_and_deletes_wait_60(self):
        from library_watch import LibraryWatch

        clock = {"now": 0.0}
        watch = LibraryWatch(clock=lambda: clock["now"])
        watch.mark_reconciled(0.0)
        watch.note("/空间/a.txt", "changed")
        clock["now"] = 5.0
        watch.note("/空间/a.txt", "changed")
        watch.note("/空间/b.txt", "deleted")
        events, reconcile = watch.due(10.0)
        self.assertEqual(events, [])
        self.assertFalse(reconcile)
        events, reconcile = watch.due(15.0)
        self.assertEqual(events, [("/空间/a.txt", "changed")])
        self.assertFalse(reconcile)
        events, _reconcile = watch.due(65.0)
        self.assertEqual(events, [("/空间/b.txt", "deleted")])
        _events, reconcile = watch.due(3600.0)
        self.assertTrue(reconcile)

    def test_start_uses_the_injected_observer(self):
        from library_watch import LibraryWatch

        class _Observer:
            def __init__(self):
                self.scheduled = []
                self.started = False

            def schedule(self, handler, root, recursive=False):
                self.scheduled.append((root, recursive))

            def start(self):
                self.started = True

            def stop(self):
                self.started = False

        made = []

        def factory():
            observer = _Observer()
            made.append(observer)
            return observer

        root = os.path.join(self.tmp, "监视")
        os.makedirs(root)
        watch = LibraryWatch(observer_factory=factory, clock=lambda: 0.0)
        watch.start(root)
        self.assertTrue(made[0].started)
        self.assertEqual(made[0].scheduled, [(os.path.abspath(root), True)])

    def test_archive_removes_the_body_only_after_the_excerpt_is_cold(self):
        from content_search import search_files
        from index_service import _path_key, register_space, update_space
        from index_store import IndexStore, SearchQuery
        from library_agent import archive_file

        root, spec, store = self._indexed_space({"冷文件.txt": "冷归档摘录还在\n"})
        path = os.path.join(root, "冷文件.txt")
        client = self._library()
        self.assertTrue(archive_file(
            path, root=root, space_id=spec.space_id, store=store, client=client))
        self.assertFalse(os.path.exists(path))
        cold = store.get_file(spec.space_id, _path_key("冷文件.txt"))
        self.assertEqual(cold["availability"], "cold")
        self.assertEqual(cold["present"], 1)
        hits = search_files(store, SearchQuery(text="冷归档摘录", scope="body")).hits
        self.assertEqual([hit.rel_path for hit in hits], ["冷文件.txt"])
        self.assertEqual(hits[0].availability, "cold")
        report = update_space(spec.space_id, store=store, read_content=True)
        self.assertTrue(report.completed, report.errors)
        self.assertEqual(
            store.get_file(spec.space_id, _path_key("冷文件.txt"))["availability"], "cold")

    def test_failed_extract_or_placement_keeps_the_local_file(self):
        import socket

        from index_service import _path_key
        from library_agent import archive_file
        from 资料库.client import LibraryClient
        from 资料库.server import Faults

        root, spec, store = self._indexed_space({
            "数据.bin": "binary",
            "笔记.txt": "留下正文\n",
            "保护.txt": "不要动\n",
            "离线.txt": "离线正文\n",
        })
        binary = os.path.join(root, "数据.bin")
        original_binary = open(binary, "rb").read()
        client = self._library()
        self.assertFalse(archive_file(
            binary, root=root, space_id=spec.space_id, store=store, client=client))
        self.assertEqual(open(binary, "rb").read(), original_binary)
        self.assertEqual(
            store.get_file(spec.space_id, _path_key("数据.bin"))["availability"], "online")
        link = os.path.join(root, "逃逸.txt")
        outside = os.path.join(self.tmp, "外面.txt")
        with open(outside, "wb") as handle:
            handle.write(b"secret")
        try:
            os.symlink(outside, link)
        except OSError as exc:
            if getattr(exc, "winerror", None) != 1314:
                raise
        else:
            self.assertFalse(archive_file(
                link, root=root, space_id=spec.space_id, store=store, client=client))
            self.assertTrue(os.path.islink(link))
        protected = os.path.join(root, "保护.txt")
        protected_bytes = open(protected, "rb").read()
        self.assertFalse(archive_file(
            protected, root=root, space_id=spec.space_id, store=store, client=client,
            protected=True))
        self.assertEqual(open(protected, "rb").read(), protected_bytes)
        note = os.path.join(root, "笔记.txt")
        note_bytes = open(note, "rb").read()
        broken = self._library(Faults(fail_placements=1))
        self.assertFalse(archive_file(
            note, root=root, space_id=spec.space_id, store=store, client=broken))
        self.assertEqual(open(note, "rb").read(), note_bytes)
        self.assertEqual(
            store.get_file(spec.space_id, _path_key("笔记.txt"))["availability"], "online")
        held = socket.socket()
        held.bind(("127.0.0.1", 0))
        port = held.getsockname()[1]
        held.close()
        offline = LibraryClient(f"http://127.0.0.1:{port}", "a" * 32)
        sample = os.path.join(root, "离线.txt")
        sample_bytes = open(sample, "rb").read()
        self.assertFalse(archive_file(
            sample, root=root, space_id=spec.space_id, store=store, client=offline))
        self.assertEqual(open(sample, "rb").read(), sample_bytes)
        self.assertEqual(
            store.get_file(spec.space_id, _path_key("离线.txt"))["availability"], "online")

    def test_open_cold_restores_bytes_and_records_the_open(self):
        import pathlib

        from index_service import _path_key
        from library_agent import archive_file, open_cold
        from library_state import opens_for
        from 资料库.directory import directory_node_id

        root, spec, store = self._indexed_space({"冷文件.txt": "冷归档摘录还在\n"})
        path = os.path.join(root, "冷文件.txt")
        original = pathlib.Path(path).read_bytes()
        client = self._library()
        httpd = self.servers[-1]
        self.assertTrue(archive_file(
            path, root=root, space_id=spec.space_id, store=store, client=client))
        self.assertTrue(open_cold(
            path, root=root, space_id=spec.space_id, store=store, client=client,
            opened_at="2026-11-29T21:41:00"))
        self.assertEqual(pathlib.Path(path).read_bytes(), original)
        self.assertEqual(
            store.get_file(spec.space_id, _path_key("冷文件.txt"))["availability"], "online")
        self.assertEqual(
            opens_for(directory_node_id("冷文件.txt")), ["2026-11-29T21:41:00"])
        states = [
            item.payload.get("state")
            for item in httpd.catalog.changes_since(0)
            if item.op == "placement"
        ]
        self.assertIn("hot", states)

    def test_interrupted_open_leaves_no_file_and_no_open_row(self):
        import pathlib

        from library_agent import archive_file, open_cold
        from library_state import opens_for
        from 资料库.directory import directory_node_id

        root, spec, store = self._indexed_space({"冷文件.txt": "冷归档摘录还在\n"})
        path = os.path.join(root, "冷文件.txt")
        client = self._library()
        httpd = self.servers[-1]
        self.assertTrue(archive_file(
            path, root=root, space_id=spec.space_id, store=store, client=client))
        httpd.shutdown()
        httpd.server_close()
        self.assertFalse(open_cold(
            path, root=root, space_id=spec.space_id, store=store, client=client,
            opened_at="2026-11-29T21:41:00"))
        self.assertFalse(os.path.exists(path))
        self.assertEqual(opens_for(directory_node_id("冷文件.txt")), [])
        self.assertFalse(pathlib.Path(str(path) + ".partial").exists())

    def test_open_does_not_overwrite_different_local_bytes(self):
        import pathlib

        from library_agent import archive_file, open_cold

        root, spec, store = self._indexed_space({"冷文件.txt": "冷归档摘录还在\n"})
        path = pathlib.Path(root, "冷文件.txt")
        client = self._library()
        self.assertTrue(archive_file(
            str(path), root=root, space_id=spec.space_id, store=store, client=client))
        path.write_bytes(b"local-other")
        self.assertFalse(open_cold(
            str(path), root=root, space_id=spec.space_id, store=store, client=client,
            opened_at="2026-11-29T21:41:00"))
        self.assertEqual(path.read_bytes(), b"local-other")

    def test_agent_stays_out_of_the_main_window(self):
        import pathlib

        from library_agent import main

        self.assertEqual(main([]), 0)
        main_source = pathlib.Path(SRC, "main.py").read_text(encoding="utf-8")
        self.assertNotIn("library_agent", main_source)
        for source in pathlib.Path(REPO, "资料库").glob("*.py"):
            self.assertNotIn("归档盒源码", source.read_text(encoding="utf-8"))

    def test_large_file_keeps_excerpt_after_cold_archive(self):
        import pathlib

        from content_search import search_files
        from index_service import _path_key, register_space, update_space
        from index_store import IndexStore, SearchQuery
        from library_agent import archive_file, open_cold
        from library_heat import MIN_BYTES
        from library_state import opens_for
        from 资料库.directory import directory_node_id

        root = os.path.join(self.tmp, "大空间")
        os.makedirs(root)
        path = os.path.join(root, "大文件.txt")
        marker = "冷归档大文件摘录标记\n"
        payload = (marker + ("x" * (MIN_BYTES + 1))).encode("utf-8")
        pathlib.Path(path).write_bytes(payload)
        store = IndexStore(self.db)
        self.addCleanup(store.close)
        spec = register_space(root, "大空间", store=store)
        report = update_space(spec.space_id, store=store, read_content=True)
        self.assertTrue(report.completed, report.errors)
        client = self._library()
        self.assertTrue(archive_file(
            path, root=root, space_id=spec.space_id, store=store, client=client))
        self.assertFalse(os.path.exists(path))
        cold = store.get_file(spec.space_id, _path_key("大文件.txt"))
        self.assertEqual(cold["availability"], "cold")
        hits = search_files(store, SearchQuery(text="冷归档大文件摘录标记", scope="body")).hits
        self.assertEqual([hit.rel_path for hit in hits], ["大文件.txt"])
        self.assertEqual(hits[0].availability, "cold")
        self.assertTrue(open_cold(
            path, root=root, space_id=spec.space_id, store=store, client=client,
            opened_at="2026-11-30T15:00:00"))
        self.assertEqual(pathlib.Path(path).read_bytes(), payload)
        self.assertEqual(
            opens_for(directory_node_id("大文件.txt")), ["2026-11-30T15:00:00"])

    def test_cli_init_status_archive_open_and_pull(self):
        import contextlib
        import io
        import pathlib

        from content_search import search_files
        from index_service import _path_key, register_space, update_space
        from index_store import IndexStore, SearchQuery
        from library_agent import library_dir, main
        from library_heat import MIN_BYTES
        from 资料库.directory import directory_node_id

        client = self._library()
        httpd = self.servers[-1]
        port = httpd.server_address[1]
        root = os.path.join(self.tmp, "cli空间")
        os.makedirs(root)
        path = os.path.join(root, "大文件.txt")
        marker = "CLI冷归档摘录还在\n"
        payload = (marker + ("y" * (MIN_BYTES + 1))).encode("utf-8")
        pathlib.Path(path).write_bytes(payload)
        store = IndexStore(self.db)
        self.addCleanup(store.close)
        spec = register_space(root, "cli空间", store=store)
        report = update_space(spec.space_id, store=store, read_content=True)
        self.assertTrue(report.completed, report.errors)
        client.upload_file(path, node_id=directory_node_id("大文件.txt"))

        base = f"http://127.0.0.1:{port}"
        self.assertEqual(
            main(["init", "--base-url", base, "--root", root, "--name", "windows"]), 0)
        self.assertTrue(os.path.exists(os.path.join(library_dir(), "endpoint.json")))
        self.assertTrue(os.path.exists(os.path.join(library_dir(), "device.json")))
        with contextlib.redirect_stdout(io.StringIO()) as status_out:
            self.assertEqual(main(["status"]), 0)
        self.assertEqual(status_out.getvalue().strip(), "通")

        with contextlib.redirect_stdout(io.StringIO()) as archive_out:
            self.assertEqual(
                main([
                    "archive", path, "--root", root,
                    "--space-id", spec.space_id, "--yes",
                ]),
                0,
            )
        self.assertEqual(archive_out.getvalue().strip(), path)
        self.assertFalse(os.path.exists(path))
        hits = search_files(store, SearchQuery(text="CLI冷归档摘录还在", scope="body")).hits
        self.assertEqual([hit.rel_path for hit in hits], ["大文件.txt"])
        self.assertEqual(
            store.get_file(spec.space_id, _path_key("大文件.txt"))["availability"], "cold")

        self.assertEqual(
            main(["open", path, "--root", root, "--space-id", spec.space_id]), 0)
        self.assertEqual(pathlib.Path(path).read_bytes(), payload)

        remote = os.path.join(self.tmp, "远程笔记.txt")
        pathlib.Path(remote).write_text("另一台\n", encoding="utf-8")
        client.upload_file(remote, node_id=directory_node_id("远程笔记.txt"))
        with contextlib.redirect_stdout(io.StringIO()) as pull_out:
            self.assertEqual(main(["pull", "--space-id", spec.space_id]), 0)
        self.assertEqual(pull_out.getvalue().strip(), "远程笔记.txt")
        self.assertFalse(os.path.exists(os.path.join(root, "远程笔记.txt")))

    def test_pull_records_remote_names_without_downloading(self):
        from content_search import search_files
        from index_service import _path_key, update_space
        from index_store import SearchQuery
        from library_agent import pull_remote
        from library_state import cursor_path, load_cursor
        from 资料库.directory import directory_node_id

        root, spec, store = self._indexed_space({"留下.txt": "本地正文\n"})
        local = os.path.join(root, "留下.txt")
        with open(local, "rb") as handle:
            local_bytes = handle.read()
        client = self._library()
        remote = os.path.join(self.tmp, "远程笔记.txt")
        with open(remote, "wb") as handle:
            handle.write("另一台的正文\n".encode())
        client.upload_file(remote, node_id=directory_node_id("远程笔记.txt"))
        other = os.path.join(self.tmp, "留下.txt")
        with open(other, "wb") as handle:
            handle.write(b"other-device")
        client.upload_file(other, node_id=directory_node_id("留下.txt"))
        added = pull_remote(client, store, spec.space_id)
        self.assertEqual(added, ["远程笔记.txt"])
        self.assertFalse(os.path.exists(os.path.join(root, "远程笔记.txt")))
        with open(local, "rb") as handle:
            self.assertEqual(handle.read(), local_bytes)
        self.assertEqual(
            store.get_file(spec.space_id, _path_key("留下.txt"))["availability"], "online")
        cold = store.get_file(spec.space_id, _path_key("远程笔记.txt"))
        self.assertEqual(cold["availability"], "cold")
        self.assertEqual(cold["present"], 1)
        hits = search_files(store, SearchQuery(text="远程笔记", scope="name")).hits
        self.assertEqual([hit.rel_path for hit in hits], ["远程笔记.txt"])
        self.assertEqual(hits[0].availability, "cold")
        self.assertGreater(load_cursor(), 0)
        self.assertTrue(cursor_path().startswith(os.environ["ARCHIVEBOX_APP_DIR"]))
        self.assertFalse(os.path.exists(os.path.join(root, "cursor.json")))
        self.assertEqual(pull_remote(client, store, spec.space_id), [])
        report = update_space(spec.space_id, store=store, read_content=True)
        self.assertTrue(report.completed, report.errors)
        self.assertEqual(
            store.get_file(spec.space_id, _path_key("远程笔记.txt"))["availability"], "cold")
        kept = load_cursor()
        self.servers[-1].shutdown()
        self.servers[-1].server_close()
        self.assertEqual(pull_remote(client, store, spec.space_id), [])
        self.assertEqual(load_cursor(), kept)

    def test_sync_records_nested_names_and_a_conflict_choice(self) -> None:
        import json
        import pathlib
        import urllib.request

        from library_agent import sync_remote
        from library_desktop import choose_conflict, link_text
        from 资料库.client import LibraryClient
        from 资料库.directory import directory_node_id

        root, spec, store = self._indexed_space({"留下.txt": "本地正文\n"})
        client = self._library()
        nested = os.path.join(self.tmp, "笔记.txt")
        pathlib.Path(nested).write_text("嵌套正文\n", encoding="utf-8")
        client.upload_file(
            nested, node_id=directory_node_id("课程/笔记.txt"), name="课程/笔记.txt")
        synced = sync_remote(client, store, spec.space_id)
        self.assertEqual(synced.added, ["课程/笔记.txt"])
        self.assertFalse(os.path.exists(os.path.join(root, "课程", "笔记.txt")))

        httpd = self.servers[-1]
        port = httpd.server_address[1]
        request = urllib.request.Request(
            f"http://127.0.0.1:{port}/devices",
            data=json.dumps({"name": "另一台"}).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(request, timeout=3) as response:
            other_id = json.loads(response.read().decode("utf-8"))["device_id"]
        other = LibraryClient(f"http://127.0.0.1:{port}", other_id)
        first = os.path.join(self.tmp, "冲突-甲.txt")
        second = os.path.join(self.tmp, "冲突-乙.txt")
        pathlib.Path(first).write_text("甲版本\n", encoding="utf-8")
        pathlib.Path(second).write_text("乙版本\n", encoding="utf-8")
        node = directory_node_id("冲突.txt")
        client.upload_file(first, node_id=node, name="冲突.txt")
        uploaded = other.upload_file(second, node_id=node, name="冲突.txt")
        self.assertTrue(uploaded.conflict)
        again = sync_remote(client, store, spec.space_id)
        self.assertTrue(again.conflicts)
        chosen = again.conflicts[0]
        self.assertTrue(choose_conflict(client, chosen["node_id"], chosen["incoming"]))
        self.assertIn("连得上", link_text(client))

    def test_parent_chain_is_recorded_and_can_be_restored(self) -> None:
        import pathlib

        from PySide6.QtWidgets import QApplication

        from library_agent import sync_remote
        from library_desktop import LibraryDialog, restore_cold_file
        from 资料库.directory import directory_node_id

        QApplication.instance() or QApplication([])
        root, spec, store = self._indexed_space({"留下.txt": "本地正文\n"})
        client = self._library()
        parent = os.path.join(self.tmp, "课程.txt")
        child = os.path.join(self.tmp, "笔记.txt")
        pathlib.Path(parent).write_text("目录占位\n", encoding="utf-8")
        pathlib.Path(child).write_text("嵌套正文\n", encoding="utf-8")
        client.upload_file(parent, node_id="parent-course", name="课程")
        client.upload_file(
            child, node_id=directory_node_id("课程/笔记.txt"),
            name="笔记.txt", parent_id="parent-course")
        synced = sync_remote(client, store, spec.space_id)
        self.assertIn("课程/笔记.txt", synced.added)
        local = os.path.join(root, "课程", "笔记.txt")
        self.assertFalse(os.path.exists(local))
        dialog = LibraryDialog(
            root, spec.space_id, client_factory=lambda: client)
        self.addCleanup(dialog.close)
        listed = [dialog.cold_files.item(i).text() for i in range(dialog.cold_files.count())]
        self.assertIn("课程/笔记.txt", listed)
        self.assertEqual(
            restore_cold_file(
                local, root=root, space_id=spec.space_id, store=store, client=client),
            "正文已取回。",
        )
        self.assertEqual(pathlib.Path(local).read_text(encoding="utf-8"), "嵌套正文\n")

    def test_declined_confirmation_keeps_the_large_file(self) -> None:
        import pathlib

        from library_desktop import archive_large_files
        from library_heat import MIN_BYTES
        from 资料库.directory import directory_node_id

        root, spec, store = self._indexed_space({})
        path = os.path.join(root, "大文件.txt")
        pathlib.Path(path).write_bytes(b"x" * (MIN_BYTES + 1))
        client = self._library()
        client.upload_file(
            path, node_id=directory_node_id("大文件.txt"), name="大文件.txt")
        done = archive_large_files(
            [path], root=root, space_id=spec.space_id, store=store,
            client=client, ask=lambda _paths: False)
        self.assertEqual(done, [])
        self.assertEqual(os.path.getsize(path), MIN_BYTES + 1)

    def test_offline_archive_does_not_delete_the_large_file(self) -> None:
        import pathlib

        from library_desktop import archive_large_files, link_text, restore_cold_file
        from library_heat import MIN_BYTES

        root, spec, store = self._indexed_space({})
        path = os.path.join(root, "大文件.txt")
        pathlib.Path(path).write_bytes(b"x" * (MIN_BYTES + 1))
        client = self._library()
        self.servers[-1].shutdown()
        self.servers[-1].server_close()
        done = archive_large_files(
            [path], root=root, space_id=spec.space_id, store=store,
            client=client, ask=lambda _paths: True)
        self.assertEqual(done, [])
        self.assertTrue(os.path.isfile(path))
        self.assertIn("连不上", link_text(client))
        self.assertIn("没有取回", restore_cold_file(
            path, root=root, space_id=spec.space_id, store=store, client=client))

    def test_open_cold_does_not_follow_a_parent_symlink(self):
        import pathlib

        from index_service import _path_key
        from library_agent import archive_file, open_cold

        root, spec, store = self._indexed_space({"子目录/冷文件.txt": "冷归档摘录还在\n"})
        path = os.path.join(root, "子目录", "冷文件.txt")
        client = self._library()
        self.assertTrue(archive_file(
            path, root=root, space_id=spec.space_id, store=store, client=client))
        parent = os.path.dirname(path)
        os.rmdir(parent)
        outside = os.path.join(self.tmp, "外面")
        os.makedirs(outside)
        secret = os.path.join(outside, "冷文件.txt")
        secret_bytes = "外面的秘密".encode()
        pathlib.Path(secret).write_bytes(secret_bytes)
        try:
            os.symlink(outside, parent)
        except OSError as exc:
            if getattr(exc, "winerror", None) != 1314:
                raise
            self.skipTest("没有创建符号链接的权限")
        self.assertFalse(open_cold(
            path, root=root, space_id=spec.space_id, store=store, client=client,
            opened_at="2026-12-03T10:00:00"))
        self.assertEqual(pathlib.Path(secret).read_bytes(), secret_bytes)
        self.assertEqual(
            store.get_file(spec.space_id, _path_key("子目录/冷文件.txt"))["availability"],
            "cold")

    def test_open_cold_does_not_overwrite_a_file_created_during_place(self):
        import pathlib
        from unittest.mock import patch

        from index_service import _path_key
        from library_agent import archive_file, open_cold
        from library_state import opens_for
        from 资料库.directory import directory_node_id

        root, spec, store = self._indexed_space({"冷文件.txt": "冷归档摘录还在\n"})
        path = os.path.join(root, "冷文件.txt")
        client = self._library()
        self.assertTrue(archive_file(
            path, root=root, space_id=spec.space_id, store=store, client=client))
        self.assertFalse(os.path.exists(path))
        real_open = os.open
        real_replace = os.replace

        def plant(file, flags, *args, **kwargs):
            base = os.fsdecode(file) if isinstance(file, (bytes, bytearray)) else file
            creat = os.O_CREAT | os.O_EXCL
            if os.path.basename(base) == "冷文件.txt" and flags & creat == creat:
                kw = {}
                if kwargs.get("dir_fd") is not None:
                    kw["dir_fd"] = kwargs["dir_fd"]
                planted = real_open(base, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600, **kw)
                os.write(planted, "别人的".encode())
                os.close(planted)
            return real_open(file, flags, *args, **kwargs)

        def refuse_replace(src, dst, *args, **kwargs):
            if os.path.abspath(dst) == os.path.abspath(path):
                raise AssertionError("取回不能用替换覆盖目标")
            return real_replace(src, dst, *args, **kwargs)

        with patch("library_agent.os.open", side_effect=plant), \
                patch("library_agent.os.replace", side_effect=refuse_replace):
            restored = open_cold(
                path, root=root, space_id=spec.space_id, store=store, client=client,
                opened_at="2026-12-03T10:01:00")
        self.assertFalse(restored)
        self.assertEqual(pathlib.Path(path).read_bytes(), "别人的".encode())
        self.assertEqual(
            store.get_file(spec.space_id, _path_key("冷文件.txt"))["availability"], "cold")
        self.assertEqual(opens_for(directory_node_id("冷文件.txt")), [])

    def test_open_cold_recreates_a_missing_parent_inside_the_space(self):
        import pathlib

        from library_agent import archive_file, open_cold

        root, spec, store = self._indexed_space({"课程/笔记.txt": "嵌套正文\n"})
        path = os.path.join(root, "课程", "笔记.txt")
        original = pathlib.Path(path).read_bytes()
        client = self._library()
        self.assertTrue(archive_file(
            path, root=root, space_id=spec.space_id, store=store, client=client))
        os.rmdir(os.path.dirname(path))
        self.assertTrue(open_cold(
            path, root=root, space_id=spec.space_id, store=store, client=client,
            opened_at="2026-12-03T10:02:00"))
        self.assertEqual(pathlib.Path(path).read_bytes(), original)

    def test_manual_protect_keeps_a_readonly_indexed_body(self):
        import pathlib

        from index_service import _path_key, register_space, update_space
        from index_store import IndexStore
        from library_agent import archive_file
        from protect_config import save_manual_protect

        root = os.path.join(self.tmp, "小保护")
        guarded = os.path.join(root, "手册")
        os.makedirs(guarded)
        save_manual_protect(root, [guarded])
        path = os.path.join(guarded, "笔记.txt")
        free = os.path.join(root, "可以.txt")
        with open(path, "w", encoding="utf-8") as handle:
            handle.write("不要冷归档\n")
        with open(free, "w", encoding="utf-8") as handle:
            handle.write("可以归档\n")
        original = pathlib.Path(path).read_bytes()
        store = IndexStore(self.db)
        self.addCleanup(store.close)
        spec = register_space(
            root, "小保护", policy={"readonly_include": ["手册"]}, store=store)
        report = update_space(spec.space_id, store=store, read_content=True)
        self.assertTrue(report.completed, report.errors)
        indexed = store.get_file(spec.space_id, _path_key("手册/笔记.txt"))
        self.assertIsNotNone(indexed)
        client = self._library()
        self.assertFalse(archive_file(
            path, root=root, space_id=spec.space_id, store=store, client=client,
            protected=False))
        self.assertEqual(pathlib.Path(path).read_bytes(), original)
        self.assertEqual(
            store.get_file(spec.space_id, _path_key("手册/笔记.txt"))["availability"],
            "online")
        self.assertTrue(archive_file(
            free, root=root, space_id=spec.space_id, store=store, client=client,
            protected=False))
        self.assertFalse(os.path.exists(free))
        self.assertEqual(pathlib.Path(path).read_bytes(), original)

    def test_unreadable_protect_config_blocks_cold_archive(self):
        import pathlib
        from unittest.mock import patch

        from library_agent import archive_file

        root, spec, store = self._indexed_space({"笔记.txt": "留下\n"})
        path = os.path.join(root, "笔记.txt")
        original = pathlib.Path(path).read_bytes()
        client = self._library()
        with patch("protect_config.load_manual_protect", side_effect=OSError("读不到")):
            self.assertFalse(archive_file(
                path, root=root, space_id=spec.space_id, store=store, client=client))
        self.assertEqual(pathlib.Path(path).read_bytes(), original)

    def test_desktop_archive_skips_a_protected_large_file(self):
        import pathlib

        from index_service import _path_key, register_space, update_space
        from index_store import IndexStore
        from library_desktop import archive_large_files
        from library_heat import MIN_BYTES
        from protect_config import save_manual_protect
        from 资料库.directory import directory_node_id

        root = os.path.join(self.tmp, "保护空间")
        guarded_dir = os.path.join(root, "手册")
        os.makedirs(guarded_dir)
        save_manual_protect(root, [guarded_dir])
        payload = ("冷归档摘录标记\n" + ("x" * (MIN_BYTES + 1))).encode()
        guarded = os.path.join(guarded_dir, "大文件.txt")
        free = os.path.join(root, "可归档.txt")
        pathlib.Path(guarded).write_bytes(payload)
        pathlib.Path(free).write_bytes(payload)
        store = IndexStore(self.db)
        self.addCleanup(store.close)
        spec = register_space(
            root, "保护空间", policy={"readonly_include": ["手册"]}, store=store)
        report = update_space(spec.space_id, store=store, read_content=True)
        self.assertTrue(report.completed, report.errors)
        self.assertIsNotNone(store.get_file(spec.space_id, _path_key("手册/大文件.txt")))
        client = self._library()
        client.upload_file(
            guarded, node_id=directory_node_id("手册/大文件.txt"), name="手册/大文件.txt")
        client.upload_file(free, node_id=directory_node_id("可归档.txt"), name="可归档.txt")
        asked = []

        def ask(paths):
            asked.extend(paths)
            return True

        done = archive_large_files(
            [guarded, free], root=root, space_id=spec.space_id, store=store,
            client=client, ask=ask)
        self.assertEqual(done, [free])
        self.assertNotIn(guarded, asked)
        self.assertEqual(pathlib.Path(guarded).read_bytes(), payload)
        self.assertFalse(os.path.exists(free))
        self.assertEqual(
            store.get_file(spec.space_id, _path_key("手册/大文件.txt"))["availability"],
            "online")

    def _indexed_space(self, files: dict[str, str]):
        from index_service import register_space, update_space
        from index_store import IndexStore

        root = os.path.join(self.tmp, "空间")
        os.makedirs(root, exist_ok=True)
        for name, text in files.items():
            _write(root, name, text)
        store = IndexStore(self.db)
        self.addCleanup(store.close)
        spec = register_space(root, "空间", store=store)
        report = update_space(spec.space_id, store=store, read_content=True)
        self.assertTrue(report.completed, report.errors)
        return root, spec, store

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
