"""主窗口里的资料库。连不上时不删除本地文件，冷归档必须先确认。"""

from __future__ import annotations

import os
import shutil
from datetime import datetime

from PySide6.QtCore import QTimer
from PySide6.QtWidgets import (
    QDialog, QDialogButtonBox, QHBoxLayout, QLabel, QListWidget,
    QMessageBox, QPushButton, QVBoxLayout,
)

from index_policy import normalize_rel
from scanner import _is_junction
from library_agent import agent_client, consume_watch, open_cold, sync_remote, upload_space
from library_heat import MIN_BYTES, archive_confirm_lines, archive_with_confirmation
from library_state import drop_pending_conflict
from 资料库.blocks import LibraryError


def link_status(client) -> tuple[bool, str]:
    try:
        online = bool(client.probe())
    except (LibraryError, OSError):
        online = False
    if online:
        return True, "资料库现在连得上。本地正文还在，冷归档要单独确认。"
    return False, "资料库暂时连不上。本地文件保持原样，不会删除。"


def link_text(client) -> str:
    return link_status(client)[1]


def safe_rel_parts(rel: object) -> list[str] | None:
    """相对路径的每一段。绝对路径、空段和 .. 都不要。"""
    if not isinstance(rel, str):
        return None
    text = normalize_rel(rel)
    if not text or text.startswith("/"):
        return None
    parts = text.split("/")
    if any(part in {"", ".", ".."} for part in parts):
        return None
    return parts


def large_online_paths(store, space_id: str, root: str) -> list[str]:
    rows = store.conn.execute(
        "SELECT rel_path FROM files "
        "WHERE space_id = ? AND availability = 'online' AND present = 1 AND size > ?",
        (space_id, MIN_BYTES),
    ).fetchall()
    paths: list[str] = []
    for row in rows:
        parts = safe_rel_parts(row["rel_path"])
        if parts is None:
            continue
        path = os.path.join(root, *parts)
        if os.path.isfile(path) and not os.path.islink(path) and not _is_junction(path):
            paths.append(path)
    return paths


def archive_large_files(
    paths: list[str],
    *,
    root: str,
    space_id: str,
    store,
    client,
    ask,
    organize_busy: bool = False,
) -> list[str]:
    if not client.probe():
        return []
    try:
        free = shutil.disk_usage(root).free
    except OSError:
        return []
    return archive_with_confirmation(
        paths,
        root=root,
        space_id=space_id,
        store=store,
        client=client,
        now=datetime.now(),
        ask=ask,
        organize_busy=organize_busy,
        free_bytes=free,
    )


def restore_cold_file(path: str, *, root: str, space_id: str, store, client) -> str:
    """把已经标冷的正文取回。连不上或校验失败时不改本地文件。"""
    if not client.probe():
        return "资料库暂时连不上，没有取回正文。"
    ok = open_cold(
        path,
        root=root,
        space_id=space_id,
        store=store,
        client=client,
        opened_at=datetime.now().isoformat(timespec="seconds"),
    )
    if ok and os.path.isfile(path):
        return "正文已取回。"
    return "没有取回。本地文件保持原样。"


def cold_rel_paths(store, space_id: str, root: str) -> list[str]:
    """本机索引里标成冷的相对路径。不表示正文已经在这台电脑上。"""
    rows = store.conn.execute(
        "SELECT rel_path FROM files "
        "WHERE space_id = ? AND availability = 'cold' AND present = 1 "
        "ORDER BY rel_path",
        (space_id, ),
    ).fetchall()
    paths: list[str] = []
    for row in rows:
        parts = safe_rel_parts(row["rel_path"])
        if parts is None:
            continue
        local = os.path.join(root, *parts)
        if os.path.islink(local) or _is_junction(local):
            continue
        paths.append("/".join(parts))
    return paths


def choose_conflict(client, node_id: str, content_id: str) -> bool:
    try:
        result = client.choose(node_id, content_id)
    except (LibraryError, OSError, AttributeError):
        return False
    ok = not result.conflict and result.content_id == content_id
    if ok:
        drop_pending_conflict(node_id)
    return ok


class LibraryDialog(QDialog):
    """当前文件夹的资料库。打开它不会直接移动整理计划里的文件。"""

    def __init__(self, root: str, space_id: str, parent=None, *,
                 organize_busy: bool = False, client_factory=None):
        super().__init__(parent)
        self.root = root
        self.space_id = space_id
        self.organize_busy = organize_busy
        self._client_factory = client_factory or agent_client
        self.setWindowTitle("资料库")
        self.resize(640, 480)
        layout = QVBoxLayout(self)
        self.status = QLabel("")
        self.status.setWordWrap(True)
        layout.addWidget(self.status)
        layout.addWidget(QLabel("本机记下的冷文件"))
        self.cold_files = QListWidget()
        layout.addWidget(self.cold_files, stretch=1)
        layout.addWidget(QLabel("这次的记录"))
        self.events = QListWidget()
        layout.addWidget(self.events, stretch=1)
        row = QHBoxLayout()
        self.btn_sync = QPushButton("记下其他设备的文件")
        self.btn_sync.clicked.connect(self._sync)
        self.btn_upload = QPushButton("上传到资料库")
        self.btn_upload.clicked.connect(self._upload)
        self.btn_archive = QPushButton("确认后归档大文件")
        self.btn_archive.clicked.connect(self._archive)
        self.btn_restore = QPushButton("取回冷文件")
        self.btn_restore.clicked.connect(self._restore)
        row.addWidget(self.btn_sync)
        row.addWidget(self.btn_upload)
        row.addWidget(self.btn_archive)
        row.addWidget(self.btn_restore)
        layout.addLayout(row)
        buttons = QDialogButtonBox(QDialogButtonBox.Close)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)
        self._refresh_status()
        self._reload_cold()
        self._watch = None
        self._timer = QTimer(self)
        self._timer.setInterval(1000)
        self._timer.timeout.connect(self._on_watch)
        self._start_watch()

    def _client(self):
        return self._client_factory()

    def _start_watch(self) -> None:
        from library_watch import LibraryWatch

        self._watch = LibraryWatch()
        self._watch.mark_reconciled()
        try:
            self._watch.start(self.root)
        except Exception:
            pass
        self._timer.start()

    def _stop_watch(self) -> None:
        self._timer.stop()
        watch = self._watch
        self._watch = None
        if watch is not None:
            watch.stop()

    def done(self, code: int) -> None:
        self._stop_watch()
        super().done(code)

    def _on_watch(self) -> None:
        if self._watch is None or self._busy():
            return
        try:
            client = self._client()
        except (LibraryError, OSError):
            return
        from index_store import IndexStore

        store = IndexStore()
        try:
            done = consume_watch(
                self._watch, root=self.root, space_id=self.space_id, store=store,
                client=client, organize_busy=self._busy())
        finally:
            store.close()
        for path in done:
            self.events.addItem(f"已上传，本地正文还在：{path}")

    def _upload(self) -> None:
        from index_store import IndexStore

        if self._busy():
            self._refresh_status()
            self.events.addItem("正在整理，先不上传。本地正文还在。")
            return
        try:
            client = self._client()
        except (LibraryError, OSError) as exc:
            self.status.setText(str(exc))
            return
        store = IndexStore()
        try:
            done = upload_space(
                self.root, self.space_id, store, client, organize_busy=self._busy())
        finally:
            store.close()
        if done is None:
            self.events.addItem("资料库暂时连不上。本地文件保持原样，不会删除。")
            return
        if not done:
            self.events.addItem("没有上传。本地正文还在。")
            return
        for path in done:
            self.events.addItem(f"已上传，本地正文还在：{path}")

    def _refresh_status(self) -> None:
        try:
            client = self._client()
        except (LibraryError, OSError) as exc:
            self.status.setText(f"还没有连上资料库。本地整理不受影响。\n{exc}")
            self.btn_sync.setEnabled(False)
            self.btn_upload.setEnabled(False)
            self.btn_archive.setEnabled(False)
            self.btn_restore.setEnabled(False)
            return
        online, text = link_status(client)
        self.status.setText(text)
        busy = self._busy()
        self.btn_sync.setEnabled(online and not busy)
        self.btn_upload.setEnabled(online and not busy)
        self.btn_archive.setEnabled(online and not busy)
        self.btn_restore.setEnabled(online)

    def _busy(self) -> bool:
        parent = self.parent()
        task = getattr(parent, "task", None)
        if task is not None and hasattr(task, "busy"):
            return bool(task.busy)
        return self.organize_busy

    def _sync(self) -> None:
        from index_store import IndexStore

        if self._busy():
            self._refresh_status()
            self.events.addItem("正在整理，先不同步。")
            return
        try:
            client = self._client()
        except (LibraryError, OSError) as exc:
            self.status.setText(str(exc))
            return
        store = IndexStore()
        try:
            result = sync_remote(client, store, self.space_id)
        finally:
            store.close()
        if not result.added and not result.conflicts:
            self.events.addItem("没有新的目录记录。")
            return
        for name in result.added:
            self.events.addItem(f"记下路径（未下载正文）：{name}")
        for item in result.conflicts:
            self._ask_conflict(client, item)
        self._reload_cold()

    def _ask_conflict(self, client, item: dict) -> None:
        box = QMessageBox(self)
        box.setWindowTitle("内容冲突")
        box.setText(
            "同一份资料有两份内容。两份都还在资料库里，选一份作为当前内容。\n"
            f"现在的：{item['incumbent'][:12]}\n"
            f"后到的：{item['incoming'][:12]}"
        )
        keep = box.addButton("保留现在的", QMessageBox.AcceptRole)
        newer = box.addButton("改用后到的", QMessageBox.ActionRole)
        box.addButton("先不选", QMessageBox.RejectRole)
        box.exec()
        chosen = item["incumbent"] if box.clickedButton() == keep else ""
        if box.clickedButton() == newer:
            chosen = item["incoming"]
        if not chosen:
            self.events.addItem(f"冲突先留着：{item['node_id']}")
            return
        if choose_conflict(client, item["node_id"], chosen):
            self.events.addItem(f"已选择内容：{chosen[:12]}")
        else:
            self.events.addItem("选择没有写入，两边内容都还在。")

    def _archive(self) -> None:
        from index_store import IndexStore

        if self._busy():
            self._refresh_status()
            self.events.addItem("正在整理，先不归档。本地正文还在。")
            return
        try:
            client = self._client()
        except (LibraryError, OSError) as exc:
            self.status.setText(str(exc))
            return
        store = IndexStore()
        try:
            paths = large_online_paths(store, self.space_id, self.root)

            def ask(candidates: list[str]) -> bool:
                if self._busy():
                    return False
                answer = QMessageBox.question(
                    self, "确认归档", archive_confirm_lines(candidates))
                return answer == QMessageBox.Yes

            done = archive_large_files(
                paths, root=self.root, space_id=self.space_id, store=store,
                client=client, ask=ask, organize_busy=self._busy(),
            )
        finally:
            store.close()
        self._reload_cold()
        if not done:
            self.events.addItem("没有归档。本地正文还在。")
            return
        for path in done:
            self.events.addItem(f"已冷归档：{path}")

    def _reload_cold(self) -> None:
        from index_store import IndexStore

        self.cold_files.clear()
        store = IndexStore()
        try:
            for rel in cold_rel_paths(store, self.space_id, self.root):
                self.cold_files.addItem(rel)
        finally:
            store.close()

    def _restore(self) -> None:
        from index_store import IndexStore

        current = self.cold_files.currentItem()
        if current is None:
            self.events.addItem("先在冷文件列表里选一项。")
            return
        parts = safe_rel_parts(current.text())
        if parts is None:
            self.events.addItem("这条路径不能取回。")
            return
        path = os.path.join(self.root, *parts)
        try:
            client = self._client()
        except (LibraryError, OSError) as exc:
            self.status.setText(str(exc))
            return
        store = IndexStore()
        try:
            message = restore_cold_file(
                path, root=self.root, space_id=self.space_id,
                store=store, client=client)
        finally:
            store.close()
        self.events.addItem(message)
        self._reload_cold()


def space_for_root(root: str):
    """已登记且根目录相同的空间。没有则返回 None。"""
    from index_store import IndexStore

    wanted = os.path.realpath(root)
    store = IndexStore()
    try:
        for spec in store.list_spaces():
            if os.path.realpath(spec.root) == wanted:
                return spec
    finally:
        store.close()
    return None
