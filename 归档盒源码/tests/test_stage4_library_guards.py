"""阶段 4：资料库只在确认后发送，取回不覆盖，空间和版本分开。"""
from __future__ import annotations

import os
import shutil
import sys
import tempfile
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

SRC = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
REPO = os.path.dirname(SRC)
if SRC not in sys.path:
    sys.path.insert(0, SRC)
if REPO not in sys.path:
    sys.path.insert(0, REPO)


def _write(root: str, rel: str, text: str) -> str:
    path = os.path.join(root, *rel.split("/"))
    parent = os.path.dirname(path)
    if parent:
        os.makedirs(parent, exist_ok=True)
    with open(path, "w", encoding="utf-8") as handle:
        handle.write(text)
    return path


class Stage4LibraryTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="archivebox_stage4_")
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

    def _indexed(self, name: str, files: dict[str, str]):
        from index_service import register_space, update_space
        from index_store import IndexStore

        root = os.path.join(self.tmp, name)
        os.makedirs(root, exist_ok=True)
        for rel, text in files.items():
            _write(root, rel, text)
        store = IndexStore(self.db)
        self.addCleanup(store.close)
        spec = register_space(root, name, store=store)
        report = update_space(spec.space_id, store=store, read_content=True)
        self.assertTrue(report.completed, report.errors)
        return root, spec, store

    def _library(self, name: str = "设备"):
        import json
        import urllib.request

        from 资料库.client import LibraryClient
        from 资料库.server import make_server

        httpd = make_server(os.path.join(self.tmp, f"库{len(self.servers)}"))
        self.servers.append(httpd)
        port = httpd.server_address[1]
        request = urllib.request.Request(
            f"http://127.0.0.1:{port}/devices",
            data=json.dumps({"name": name}).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(request, timeout=3) as response:
            device_id = json.loads(response.read().decode("utf-8"))["device_id"]
        return LibraryClient(f"http://127.0.0.1:{port}", device_id)

    def test_place_file_keeps_existing_target_and_partial(self):
        from library_agent import place_file

        src_dir = os.path.join(self.tmp, "来源")
        dst_dir = os.path.join(self.tmp, "目标")
        os.makedirs(src_dir)
        os.makedirs(dst_dir)
        src = os.path.join(src_dir, "正文.bin")
        dest = os.path.join(dst_dir, "正文.bin")
        partial = dest + ".partial"
        with open(src, "wb") as handle:
            handle.write(b"new-bytes")
        with open(dest, "wb") as handle:
            handle.write(b"keep-target")
        with open(partial, "wb") as handle:
            handle.write(b"keep-partial")
        with self.assertRaises(FileExistsError):
            place_file(src, dest)
        with open(dest, "rb") as handle:
            self.assertEqual(handle.read(), b"keep-target")
        with open(partial, "rb") as handle:
            self.assertEqual(handle.read(), b"keep-partial")
        self.assertTrue(os.path.exists(src))

    def test_manifest_drops_protected_paths_and_refuses_a_changed_file(self):
        from library_transfer import build_upload_manifest, send_confirmed_manifest

        root, spec, store = self._indexed("空间", {"笔记.txt": "原文\n"})
        note = os.path.join(root, "笔记.txt")
        history = _write(root, ".organizer/history.db", "secret")
        outside = _write(self.tmp, "外面.txt", "nope")
        manifest = build_upload_manifest(
            root, spec.space_id, [note, history, outside],
            dataset_id="dataset-a", destination="我的资料库")
        self.assertEqual([item.rel for item in manifest.included], ["笔记.txt"])
        reasons = {item.rel: item.reason for item in manifest.excluded}
        self.assertIn("整理记录", reasons[".organizer/history.db"])
        outside_reason = next(reason for rel, reason in reasons.items() if rel.endswith("外面.txt"))
        self.assertIn("外面", outside_reason)

        class _Client:
            def __init__(self):
                self.uploads = []

            def upload_file(self, path, **kwargs):
                self.uploads.append((path, kwargs.get("node_id")))

        client = _Client()
        with open(note, "w", encoding="utf-8") as handle:
            handle.write("改过了\n")
        result = send_confirmed_manifest(manifest, store=store, client=client)
        self.assertTrue(result.stale)
        self.assertEqual(client.uploads, [])
        self.assertEqual(open(note, encoding="utf-8").read(), "改过了\n")

    def test_confirmed_upload_sends_only_the_listed_bytes(self):
        import urllib.parse

        from 资料库.directory import directory_node_id
        from library_transfer import build_upload_manifest, send_confirmed_manifest

        root, spec, store = self._indexed("空间", {"笔记.txt": "确认正文\n"})
        note = os.path.join(root, "笔记.txt")
        client = self._library()
        manifest = build_upload_manifest(
            root, spec.space_id, [note],
            dataset_id="dataset-a", destination="我的资料库")
        result = send_confirmed_manifest(manifest, store=store, client=client)
        self.assertFalse(result.stale)
        self.assertEqual(result.sent, [note])
        node = client._json(
            "GET", "/nodes/" + urllib.parse.quote(
                directory_node_id("笔记.txt", "dataset-a"), safe=""))
        self.assertTrue(node.get("content_id"))
        self.assertTrue(os.path.exists(note))

    def test_second_space_cannot_read_the_first_datasets_file(self):
        from content_search import search_files
        from index_store import SearchQuery
        from library_agent import sync_remote, upload_local
        from library_state import cursor_for_dataset, legacy_cursor, save_cursor

        root_a, spec_a, store = self._indexed("空间甲", {"笔记.txt": "甲空间标记\n"})
        _root_b, spec_b, _store_b = self._indexed("空间乙", {"笔记.txt": "乙本地\n"})
        client = self._library()
        self.assertTrue(upload_local(
            os.path.join(root_a, "笔记.txt"),
            root=root_a, space_id=spec_a.space_id, store=store, client=client,
            dataset_id="dataset-a"))
        save_cursor(9)
        synced = sync_remote(client, store, spec_a.space_id, dataset_id="dataset-a")
        self.assertEqual(synced.added, [])
        other = sync_remote(client, store, spec_b.space_id, dataset_id="dataset-b")
        self.assertEqual(other.added, [])
        hits = search_files(store, SearchQuery(text="甲空间标记", scope="body")).hits
        self.assertTrue(any(hit.space_id == spec_a.space_id for hit in hits))
        self.assertFalse(any(hit.space_id == spec_b.space_id and hit.availability == "cold"
                             for hit in hits))
        self.assertEqual(legacy_cursor(), 9)
        self.assertNotEqual(cursor_for_dataset("dataset-a"), 9)
        self.assertNotEqual(cursor_for_dataset("dataset-b"), 9)

    def test_choose_replaces_the_old_excerpt_and_retrieve_uses_that_version(self):
        import pathlib

        from content_search import search_files
        from index_service import register_space
        from index_store import IndexStore, SearchQuery
        from library_agent import retrieve_into, sync_remote, upload_local
        from 资料库.directory import directory_node_id
        from 资料库.hashing import sha256_file

        root, spec, store = self._indexed("空间甲", {"笔记.txt": "旧稿标记\n"})
        path = os.path.join(root, "笔记.txt")
        client = self._library("甲")
        self.assertTrue(upload_local(
            path, root=root, space_id=spec.space_id, store=store, client=client))
        other_root = os.path.join(self.tmp, "空间乙")
        os.makedirs(other_root)
        other = IndexStore(os.path.join(self.tmp, "other.db"))
        self.addCleanup(other.close)
        other_spec = register_space(other_root, "空间乙", store=other)
        first = sync_remote(client, other, other_spec.space_id)
        self.assertEqual(first.added, ["笔记.txt"])
        hits = search_files(other, SearchQuery(text="旧稿标记", scope="body")).hits
        self.assertEqual([hit.rel_path for hit in hits], ["笔记.txt"])
        self.assertFalse(os.path.exists(os.path.join(other_root, "笔记.txt")))

        updated = os.path.join(self.tmp, "新稿.txt")
        pathlib.Path(updated).write_text("新稿标记\n", encoding="utf-8")
        node = directory_node_id("笔记.txt")
        uploaded = client.upload_file(
            updated, node_id=node, name="笔记.txt",
            excerpt=[{"position": 0, "location": "全文", "text": "新稿标记"}])
        self.assertTrue(uploaded.conflict)
        chosen = sha256_file(updated)
        client.choose(node, chosen)
        again = sync_remote(client, other, other_spec.space_id)
        self.assertTrue(again.conflicts or again.added is not None)
        old_hits = search_files(other, SearchQuery(text="旧稿标记", scope="body")).hits
        new_hits = search_files(other, SearchQuery(text="新稿标记", scope="body")).hits
        self.assertEqual(old_hits, [])
        self.assertEqual([hit.rel_path for hit in new_hits], ["笔记.txt"])

        target = os.path.join(other_root, "笔记.txt")
        status = retrieve_into(
            target, root=other_root, space_id=other_spec.space_id, store=other,
            client=client, opened_at="2026-12-04T21:00:00", content_id=chosen)
        self.assertEqual(status, "saved")
        self.assertEqual(pathlib.Path(target).read_text(encoding="utf-8"), "新稿标记\n")
        self.assertEqual(sha256_file(target), chosen)

    def test_failed_receipt_keeps_the_saved_file_and_retry_does_not_rewrite(self):
        import pathlib

        from library_agent import archive_file, retrieve_into
        from 资料库.blocks import LibraryError

        root, spec, store = self._indexed("空间", {"冷文件.txt": "冷归档摘录还在\n"})
        path = os.path.join(root, "冷文件.txt")
        client = self._library()
        self.assertTrue(archive_file(
            path, root=root, space_id=spec.space_id, store=store, client=client))
        self.assertFalse(os.path.exists(path))
        real_json = client._json
        downloads = {"n": 0}
        real_download = client.download_content

        def fail_receipt(method, url, payload=None):
            if method == "POST" and url == "/placements":
                raise LibraryError("receipt failed")
            return real_json(method, url, payload)

        def count_download(content_id, dest):
            downloads["n"] += 1
            return real_download(content_id, dest)

        client._json = fail_receipt
        client.download_content = count_download
        status = retrieve_into(
            path, root=root, space_id=spec.space_id, store=store, client=client,
            opened_at="2026-12-04T21:10:00")
        self.assertEqual(status, "pending")
        self.assertEqual(pathlib.Path(path).read_text(encoding="utf-8"), "冷归档摘录还在\n")
        first_downloads = downloads["n"]
        self.assertGreaterEqual(first_downloads, 1)
        client._json = real_json
        status = retrieve_into(
            path, root=root, space_id=spec.space_id, store=store, client=client,
            opened_at="2026-12-04T21:11:00")
        self.assertEqual(status, "saved")
        self.assertEqual(downloads["n"], first_downloads)
        self.assertEqual(pathlib.Path(path).read_text(encoding="utf-8"), "冷归档摘录还在\n")

    def test_cancel_stops_before_the_next_file_and_protected_paths_stay_out(self):
        import time
        from unittest.mock import patch

        from PySide6.QtWidgets import QApplication, QMessageBox

        from library_desktop import LibraryDialog
        from library_state import save_binding

        os.environ["ARCHIVEBOX_LIBRARY_TRIAL"] = "1"
        self.addCleanup(os.environ.pop, "ARCHIVEBOX_LIBRARY_TRIAL", None)
        app = QApplication.instance() or QApplication([])
        root, spec, _store = self._indexed("空间", {"一.txt": "一\n", "二.txt": "二\n", "保密/内.txt": "不要\n"})
        save_binding(spec.space_id, root, "dataset-a", "我的资料库")
        client = self._library()
        dialog = LibraryDialog(
            root, spec.space_id, client_factory=lambda: client,
            protected=[os.path.join(root, "保密")])
        self.addCleanup(dialog.close)
        one = os.path.join(root, "一.txt")
        two = os.path.join(root, "二.txt")
        hidden = os.path.join(root, "保密", "内.txt")
        seen = {}

        def question(_parent, _title, text):
            seen["text"] = text
            return QMessageBox.No

        with patch("PySide6.QtWidgets.QFileDialog.getOpenFileNames",
                   return_value=([hidden], "")), \
                patch("library_desktop.QMessageBox.question", side_effect=question):
            dialog.btn_upload.click()
        self.assertIn("保护目录", seen["text"])
        self.assertEqual(dialog.events.item(dialog.events.count() - 1).text(), "已取消上传。本地文件还在。")

        real_upload = __import__("library_transfer").upload_local

        def stop_after_first(path, **kwargs):
            if dialog._worker is not None:
                dialog._worker.request_cancel()
            return real_upload(path, **kwargs)

        with patch("library_transfer.upload_local", side_effect=stop_after_first), \
                patch("PySide6.QtWidgets.QFileDialog.getOpenFileNames",
                      return_value=([one, two], "")), \
                patch("library_desktop.QMessageBox.question", return_value=QMessageBox.Yes):
            dialog.btn_upload.click()
            deadline = time.monotonic() + 8
            while time.monotonic() < deadline:
                app.processEvents()
                if not dialog._job_running() and not dialog._transfer_busy:
                    break
                time.sleep(0.02)
            else:
                self.fail("上传任务没有结束")
        texts = [dialog.events.item(i).text() for i in range(dialog.events.count())]
        self.assertTrue(any(text.startswith("已上传") and text.endswith(one) for text in texts))
        self.assertFalse(any(two in text and text.startswith("已上传") for text in texts))
        self.assertTrue(any(text.startswith("已停止") for text in texts))
        self.assertTrue(os.path.isfile(one))
        self.assertTrue(os.path.isfile(two))

    def _node(self, client, rel: str, dataset_id: str):
        import urllib.parse

        from 资料库.blocks import LibraryError
        from 资料库.directory import directory_node_id

        try:
            return client._json(
                "GET", "/nodes/" + urllib.parse.quote(
                    directory_node_id(rel, dataset_id), safe=""))
        except LibraryError:
            return None

    def test_change_after_confirm_is_not_sent(self):
        import hashlib

        from library_transfer import build_upload_manifest, send_confirmed_manifest

        root, spec, store = self._indexed("空间", {"笔记.txt": "确认正文\n"})
        note = os.path.join(root, "笔记.txt")
        client = self._library()
        manifest = build_upload_manifest(
            root, spec.space_id, [note],
            dataset_id="dataset-a", destination="我的资料库")
        real = client.upload_file

        def wrapped(path, **kwargs):
            with open(path, "w", encoding="utf-8") as handle:
                handle.write("偷换正文\n")
            return real(path, **kwargs)

        client.upload_file = wrapped
        result = send_confirmed_manifest(manifest, store=store, client=client)
        self.assertTrue(result.stale)
        self.assertEqual(result.sent, [])
        stolen = hashlib.sha256("偷换正文\n".encode()).hexdigest()
        node = self._node(client, "笔记.txt", "dataset-a")
        if node is not None:
            self.assertNotEqual(node.get("content_id"), stolen)

    def test_second_file_change_keeps_the_first_and_stops(self):
        import hashlib

        from library_transfer import build_upload_manifest, send_confirmed_manifest

        root, spec, store = self._indexed("空间", {"一.txt": "第一份\n", "二.txt": "第二份\n"})
        one = os.path.join(root, "一.txt")
        two = os.path.join(root, "二.txt")
        client = self._library()
        manifest = build_upload_manifest(
            root, spec.space_id, [one, two],
            dataset_id="dataset-a", destination="我的资料库")
        real = client.upload_file

        def wrapped(path, **kwargs):
            if os.path.basename(path) == "二.txt":
                with open(path, "w", encoding="utf-8") as handle:
                    handle.write("偷换二\n")
            return real(path, **kwargs)

        client.upload_file = wrapped
        result = send_confirmed_manifest(manifest, store=store, client=client)
        self.assertTrue(result.stale)
        self.assertEqual(result.sent, [one])
        stolen = hashlib.sha256("偷换二\n".encode()).hexdigest()
        node = self._node(client, "二.txt", "dataset-a")
        if node is not None:
            self.assertNotEqual(node.get("content_id"), stolen)

    def test_upload_local_refuses_organizer_history(self):
        from library_agent import upload_local

        root, spec, store = self._indexed("空间", {"笔记.txt": "普通正文\n"})
        history = _write(root, ".organizer/history.db", "secret-bytes")
        client = self._library()
        calls = {"n": 0}
        real = client.upload_file

        def wrapped(path, **kwargs):
            calls["n"] += 1
            return real(path, **kwargs)

        client.upload_file = wrapped
        self.assertFalse(upload_local(
            history, root=root, space_id=spec.space_id, store=store, client=client,
            dataset_id="dataset-a"))
        self.assertEqual(calls["n"], 0)
        with open(history, "rb") as handle:
            self.assertEqual(handle.read(), b"secret-bytes")
        note = os.path.join(root, "笔记.txt")
        self.assertTrue(upload_local(
            note, root=root, space_id=spec.space_id, store=store, client=client,
            dataset_id="dataset-a"))
        self.assertEqual(calls["n"], 1)
        node = self._node(client, "笔记.txt", "dataset-a")
        self.assertTrue(node and node.get("content_id"))

    def test_retrieve_does_not_delete_a_preexisting_download_name(self):
        import pathlib
        import uuid
        from unittest.mock import patch

        from library_agent import archive_file, retrieve_into
        from 资料库.hashing import sha256_file

        root, spec, store = self._indexed("空间", {"冷文件.txt": "冷归档摘录还在\n"})
        path = os.path.join(root, "冷文件.txt")
        original = sha256_file(path)
        client = self._library()
        self.assertTrue(archive_file(
            path, root=root, space_id=spec.space_id, store=store, client=client))
        fixed = uuid.UUID("12345678123456781234567812345678")
        decoy = os.path.join(root, f".archivebox-{fixed.hex}.download")
        with open(decoy, "wb") as handle:
            handle.write(b"keep-name")
        with patch("library_agent.uuid.uuid4", return_value=fixed):
            status = retrieve_into(
                path, root=root, space_id=spec.space_id, store=store, client=client,
                opened_at="2026-12-04T22:40:00")
        self.assertIn(status, {"saved", "pending"})
        with open(decoy, "rb") as handle:
            self.assertEqual(handle.read(), b"keep-name")
        self.assertEqual(sha256_file(path), original)
        self.assertEqual(pathlib.Path(path).read_text(encoding="utf-8"), "冷归档摘录还在\n")

    def test_version_brief_does_not_point_at_a_missing_mtime(self):
        from PySide6.QtWidgets import QApplication

        from library_desktop import LibraryDialog

        QApplication.instance() or QApplication([])

        root, spec, _store = self._indexed("空间", {"笔记.txt": "正文\n"})

        class Offline:
            def probe(self):
                return False

        dialog = LibraryDialog(root, spec.space_id, client_factory=lambda: Offline())
        self.addCleanup(dialog.close)

        class Brief:
            def _json(self, method, url, payload=None):
                return {"size": 12}

            def fetch_excerpt(self, content_id):
                return [{"text": "摘录句子"}]

        text = dialog._version_brief(Brief(), "现在的版本", "a" * 64)
        self.assertIn("设备和修改时间未随这一版单独记下", text)
        self.assertNotIn("见详情里的摘要", text)

    def test_selecting_a_cold_row_makes_restore_the_default(self):
        from PySide6.QtWidgets import QApplication

        from library_desktop import LibraryDialog

        QApplication.instance() or QApplication([])
        from library_state import save_binding

        os.environ["ARCHIVEBOX_LIBRARY_TRIAL"] = "1"
        self.addCleanup(os.environ.pop, "ARCHIVEBOX_LIBRARY_TRIAL", None)
        root, spec, _store = self._indexed("空间", {"笔记.txt": "正文\n"})
        save_binding(spec.space_id, root, "dataset-a", "我的资料库")
        client = self._library()
        dialog = LibraryDialog(root, spec.space_id, client_factory=lambda: client)
        self.addCleanup(dialog.close)
        dialog.cold_files.addItem("笔记.txt")
        dialog.cold_files.setCurrentRow(dialog.cold_files.count() - 1)
        self.assertTrue(dialog.btn_restore.isEnabled())
        self.assertTrue(dialog.btn_restore.isDefault())
        self.assertFalse(dialog.btn_upload.isDefault())

    def test_restore_stays_disabled_when_trial_is_off(self):
        from PySide6.QtWidgets import QApplication

        from library_desktop import LibraryDialog

        QApplication.instance() or QApplication([])

        os.environ.pop("ARCHIVEBOX_LIBRARY_TRIAL", None)
        root, spec, _store = self._indexed("空间", {"笔记.txt": "正文\n"})
        client = self._library()
        dialog = LibraryDialog(root, spec.space_id, client_factory=lambda: client)
        self.addCleanup(dialog.close)
        dialog.cold_files.addItem("笔记.txt")
        dialog.cold_files.setCurrentRow(dialog.cold_files.count() - 1)
        self.assertFalse(dialog.btn_restore.isEnabled())
        self.assertFalse(dialog.btn_restore.isDefault())


if __name__ == "__main__":
    unittest.main()
