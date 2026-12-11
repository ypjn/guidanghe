"""主窗口里的资料库。连不上时不删除本地文件，冷归档必须先确认。"""

from __future__ import annotations

import os
import shutil
from datetime import datetime

from PySide6.QtCore import QThread, Qt, QTimer, Signal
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


def library_trial_enabled() -> bool:
    """上传和取回默认关闭。环境变量或偏好可单独打开合成试用。"""
    if os.environ.get("ARCHIVEBOX_LIBRARY_TRIAL") == "1":
        return True
    try:
        import product_prefs
        return bool(product_prefs.load_prefs().library_trial_enabled)
    except Exception:
        return False


def restore_cold_file(path: str, *, root: str, space_id: str, store, client,
                      content_id: str | None = None, dataset_id: str | None = None,
                      cancel: list | None = None) -> str:
    """把已经标冷的正文取回。连不上、校验失败或目标已存在时不覆盖本地文件。"""
    from library_agent import retrieve_into

    status = retrieve_into(
        path,
        root=root,
        space_id=space_id,
        store=store,
        client=client,
        opened_at=datetime.now().isoformat(timespec="seconds"),
        content_id=content_id,
        dataset_id=dataset_id,
        cancel=cancel,
    )
    if status == "cancelled":
        return "已取消取回。本地文件保持原样。"
    if status == "saved" and os.path.isfile(path):
        return "正文已取回。"
    if status == "pending" and os.path.isfile(path):
        return f"已保存到{path}，待同步"
    if status == "offline":
        return "资料库暂时连不上，没有取回正文。"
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


class _LibraryWorker(QThread):
    """一次资料库传输。信号带序号，过期结果只结算一次。"""

    finished_ok = Signal(int, object)
    failed = Signal(int, str)
    progressed = Signal(int, int, str)

    def __init__(self, seq: int, work, parent=None):
        super().__init__(parent)
        self.seq = seq
        self._work = work
        self.cancel = [False]

    def request_cancel(self) -> None:
        self.cancel[0] = True

    def run(self) -> None:
        try:
            self.finished_ok.emit(self.seq, self._work(self.cancel, self.progressed.emit))
        except Exception as exc:
            self.failed.emit(self.seq, str(exc))


class LibraryDialog(QDialog):
    """当前文件夹的资料库。打开它不会直接移动整理计划里的文件。"""

    def __init__(self, root: str, space_id: str, parent=None, *,
                 organize_busy: bool = False, client_factory=None,
                 protected=None):
        super().__init__(parent)
        self.root = root
        self.space_id = space_id
        self.organize_busy = organize_busy
        self._client_factory = client_factory or agent_client
        self.setWindowTitle("资料库")
        self.resize(760, 520)
        layout = QVBoxLayout(self)
        self.binding_label = QLabel("当前空间  未绑定    目标资料库  —    未连接")
        self.binding_label.setWordWrap(True)
        self.binding_label.setAccessibleName("资料库绑定状态")
        layout.addWidget(self.binding_label)
        self.status = QLabel("")
        self.status.setWordWrap(True)
        layout.addWidget(self.status)
        layout.addWidget(QLabel("资料库文件"))
        self.cold_files = QListWidget()
        self.cold_files.setTextElideMode(Qt.ElideMiddle)
        self.cold_files.currentItemChanged.connect(lambda *_args: self._sync_primary_action())
        layout.addWidget(self.cold_files, stretch=1)
        layout.addWidget(QLabel("这次的记录"))
        self.events = QListWidget()
        layout.addWidget(self.events, stretch=1)
        row = QHBoxLayout()
        self.btn_sync = QPushButton("记下其他设备的文件")
        self.btn_sync.clicked.connect(self._sync)
        self.btn_upload = QPushButton("选择要上传的文件")
        self.btn_upload.clicked.connect(self._upload)
        self.btn_bind = QPushButton("绑定此空间")
        self.btn_bind.clicked.connect(self._bind)
        self.btn_archive = QPushButton("确认后归档大文件")
        self.btn_archive.clicked.connect(self._archive)
        if os.environ.get("ARCHIVEBOX_LIBRARY_COLD") != "1":
            self.btn_archive.hide()
        self.btn_restore = QPushButton("取回选中文件")
        self.btn_restore.clicked.connect(self._restore)
        row.addWidget(self.btn_bind)
        row.addWidget(self.btn_sync)
        row.addWidget(self.btn_upload)
        row.addWidget(self.btn_archive)
        row.addWidget(self.btn_restore)
        layout.addLayout(row)
        self.btn_cancel_job = QPushButton("停止这次传输")
        self.btn_cancel_job.setProperty("role", "danger")
        self.btn_cancel_job.clicked.connect(self._cancel_job)
        self.btn_cancel_job.hide()
        layout.addWidget(self.btn_cancel_job)
        buttons = QDialogButtonBox(QDialogButtonBox.Close)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)
        self._protected = list(protected or [])
        self._cancel = [False]
        self._worker = None
        self._job_seq = 0
        self._settled_seq = 0
        self._transfer_busy = False
        self._job_focus = None
        self._refresh_status()
        self._reload_cold()
        self._watch = None
        self._timer = QTimer(self)
        self._timer.setInterval(1000)
        self._timer.timeout.connect(self._on_watch)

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

    def running_workers(self):
        worker = self._worker
        if worker is not None and worker.isRunning():
            return [worker]
        return []

    def done(self, code: int) -> None:
        self._cancel_job()
        self._job_seq += 1
        self._stop_watch()
        super().done(code)

    def _job_running(self) -> bool:
        worker = self._worker
        return worker is not None and worker.isRunning()

    def _start_job(self, work, on_ok, focus) -> None:
        if self._job_running():
            self.events.addItem("上一次传输还没结束。可以停止这次传输。")
            return
        self._job_seq += 1
        seq = self._job_seq
        worker = _LibraryWorker(seq, work, self)
        self._worker = worker
        self._job_focus = focus
        self._transfer_busy = True
        self.btn_cancel_job.show()
        self.btn_cancel_job.setEnabled(True)
        self._refresh_status()
        self.status.setText("正在传输。可以停止这次操作，窗口仍可关闭。")

        def settle_ok(done_seq: int, result, worker=worker) -> None:
            self._settle(done_seq, worker, lambda: on_ok(result))

        def settle_fail(done_seq: int, message: str, worker=worker) -> None:
            def report() -> None:
                self.events.addItem(f"{message} 可以再试一次。")

            self._settle(done_seq, worker, report)

        worker.progressed.connect(self._on_job_progress, Qt.QueuedConnection)
        worker.finished_ok.connect(settle_ok, Qt.QueuedConnection)
        worker.failed.connect(settle_fail, Qt.QueuedConnection)
        worker.start()

    def _on_job_progress(self, index: int, total: int, name: str) -> None:
        if not self._transfer_busy:
            return
        self.status.setText(f"正在传输 {index}/{total}：{name}。可以停止这次操作。")

    def _settle(self, done_seq: int, worker, report) -> None:
        if done_seq != self._job_seq or done_seq == self._settled_seq:
            return
        parent = self.parent()
        if getattr(parent, "_closing", False) or getattr(parent, "_close_pending", False):
            self._settled_seq = done_seq
            if self._worker is worker:
                self._worker = None
            self._transfer_busy = False
            return
        self._settled_seq = done_seq
        if self._worker is worker:
            self._worker = None
        self._transfer_busy = False
        self.btn_cancel_job.hide()
        report()
        self._reload_cold()
        self._refresh_status()
        focus = self._job_focus
        if focus is not None:
            focus.setFocus(Qt.OtherFocusReason)

    def _cancel_job(self) -> None:
        worker = self._worker
        if worker is not None:
            worker.request_cancel()
        self.btn_cancel_job.setEnabled(False)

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
        from PySide6.QtWidgets import QFileDialog

        from library_state import load_binding
        from library_transfer import build_upload_manifest, send_confirmed_manifest

        if not library_trial_enabled():
            self.events.addItem("资料库内测默认关闭，没有发送。")
            return
        if self._busy():
            self._refresh_status()
            self.events.addItem("正在整理，先不上传。本地正文还在。")
            return
        binding = load_binding()
        if not self._binding_matches(binding):
            self.events.addItem("还没有绑定这个空间，没有发送。")
            return
        paths, _chosen = QFileDialog.getOpenFileNames(
            self, "选择要上传的文件", self.root)
        if not paths:
            return
        manifest = build_upload_manifest(
            self.root, self.space_id, paths,
            dataset_id=binding["dataset_id"],
            destination=binding["dataset_name"],
            protected=self._protected,
        )
        if not self._confirm_upload(manifest):
            self.events.addItem("已取消上传。本地文件还在。")
            self.btn_upload.setFocus(Qt.OtherFocusReason)
            return
        protected = list(self._protected)
        organize_busy = self._busy()

        def work(cancel, progress):
            from index_store import IndexStore

            client = self._client()
            store = IndexStore()
            try:
                result = send_confirmed_manifest(
                    manifest, store=store, client=client,
                    protected=protected, organize_busy=organize_busy,
                    cancel=cancel, on_progress=progress)
            finally:
                store.close()
            return result, bool(cancel[0])

        def done(payload) -> None:
            result, cancelled = payload
            if result.stale:
                self.events.addItem("文件在确认后有变化，这次没有发送。请重新选择。")
                return
            for path in result.sent:
                self.events.addItem(f"已上传，本地正文还在：{path}")
            for path in result.failed:
                self.events.addItem(f"没有上传：{path}。可以再试一次。")
            if cancelled:
                self.events.addItem("已停止。已经上传的还在资料库，剩下的没有发送。")
            elif not result.sent and not result.failed:
                self.events.addItem("没有上传。本地正文还在。")

        self._start_job(work, done, self.btn_upload)

    def _binding_matches(self, binding: dict | None) -> bool:
        if not binding:
            return False
        try:
            same_root = os.path.realpath(binding["root"]) == os.path.realpath(self.root)
        except OSError:
            return False
        return binding.get("space_id") == self.space_id and same_root

    def _confirm_upload(self, manifest) -> bool:
        included = manifest.included
        excluded = manifest.excluded
        lines = [
            f"空间：{self.space_id}",
            f"目标资料库：{manifest.destination}",
            f"将上传 {len(included)} 个文件，共 {manifest.total_bytes} 字节。",
            "上传正文和可提取的摘录。本机文件会保留。",
        ]
        if included:
            lines.append("文件：")
            lines.extend(f"  {item.rel}" for item in included[:12])
        if excluded:
            lines.append("不上传：")
            lines.extend(f"  {item.rel}（{item.reason}）" for item in excluded[:12])
        answer = QMessageBox.question(self, "确认上传", "\n".join(lines))
        return answer == QMessageBox.Yes

    def _bind(self) -> None:
        import uuid

        from PySide6.QtWidgets import QInputDialog

        from library_state import legacy_cursor, save_binding

        if not library_trial_enabled():
            self.events.addItem("资料库内测默认关闭，没有绑定，也没有发送。")
            return
        name, ok = QInputDialog.getText(
            self, "绑定资料库", "目标资料库名称", text="我的资料库")
        if not ok or not str(name).strip():
            return
        dataset, ok = QInputDialog.getText(
            self, "绑定资料库", "数据集标识。另一台设备要填同一个。",
            text=uuid.uuid4().hex)
        if not ok or not str(dataset).strip():
            return
        save_binding(self.space_id, self.root, str(dataset).strip(), str(name).strip())
        legacy = legacy_cursor()
        if legacy:
            self.events.addItem(
                f"保留了旧的同步位置 {legacy}，没有自动套到这个资料库。")
        self.events.addItem("已绑定。绑定本身不会上传文件。")
        self._refresh_status()

    def _version_brief(self, client, title: str, content_id: str) -> str:
        import urllib.parse

        size = "大小未知"
        excerpt = "没有可用摘录"
        try:
            found = client._json(
                "GET", "/contents/" + urllib.parse.quote(content_id, safe=""))
            size = f"大小 {found.get('size', '未知')} 字节"
        except (LibraryError, OSError, AttributeError):
            pass
        try:
            chunks = client.fetch_excerpt(content_id)
        except (LibraryError, OSError, AttributeError):
            chunks = []
        for chunk in chunks:
            if isinstance(chunk, dict) and isinstance(chunk.get("text"), str) and chunk["text"].strip():
                excerpt = "摘录：" + chunk["text"].strip().replace("\n", " ")[:80]
                break
        return (
            f"{title}：设备和修改时间未随这一版单独记下；"
            f"{size}；{excerpt}"
        )

    def _refresh_status(self) -> None:
        try:
            client = self._client()
        except (LibraryError, OSError) as exc:
            self.status.setText(f"还没有连上资料库。本地整理不受影响。\n{exc}")
            from library_state import load_binding
            binding = load_binding()
            bound = self._binding_matches(binding)
            trial = library_trial_enabled()
            space_name = os.path.basename(self.root.rstrip(os.sep)) or self.root
            if bound:
                head = (
                    f"当前空间  {space_name}    目标资料库  {binding['dataset_name']}    离线"
                )
            else:
                head = (
                    f"当前空间  {space_name}    目标资料库  —    "
                    f"{'未绑定' if trial else '内测未开启'}"
                )
            self.binding_label.setText(head)
            self.btn_bind.setEnabled(trial and not self._transfer_busy)
            self.btn_sync.setEnabled(False)
            self.btn_upload.setEnabled(False)
            self.btn_archive.setEnabled(False)
            self.btn_restore.setEnabled(False)
            return
        online, text = link_status(client)
        from library_state import load_binding
        binding = load_binding()
        bound = self._binding_matches(binding)
        trial = library_trial_enabled()
        space_name = os.path.basename(self.root.rstrip(os.sep)) or self.root
        if bound:
            head = (
                f"当前空间  {space_name}    目标资料库  {binding['dataset_name']}"
                f"    {'已连接' if online else '离线'}"
            )
        else:
            head = f"当前空间  {space_name}    目标资料库  —    {'未绑定' if trial else '内测未开启'}"
        self.binding_label.setText(head)
        if not trial:
            text += "\n资料库内测默认关闭。打开窗口不会上传。"
        self.status.setText(text)
        busy = self._busy() or self._transfer_busy
        self.btn_bind.setEnabled(trial and not busy)
        self.btn_sync.setEnabled(online and not busy and trial and bound)
        self.btn_upload.setEnabled(online and not busy and trial and bound)
        self.btn_archive.setEnabled(online and not busy and trial and bound)
        self.btn_restore.setEnabled(online and trial and bound and not self._transfer_busy)
        self._sync_primary_action()

    def _sync_primary_action(self) -> None:
        from library_state import load_binding

        trial = library_trial_enabled()
        bound = self._binding_matches(load_binding())
        selected = self.cold_files.currentItem() is not None
        if (
            selected and trial and bound and not self._transfer_busy
            and self.btn_restore.isEnabled()
        ):
            self.btn_restore.setDefault(True)
            self.btn_upload.setDefault(False)
            return
        self.btn_upload.setDefault(True)
        self.btn_restore.setDefault(False)

    def _busy(self) -> bool:
        parent = self.parent()
        task = getattr(parent, "task", None)
        if task is not None and hasattr(task, "busy"):
            return bool(task.busy)
        return self.organize_busy

    def _sync(self) -> None:
        if self._busy():
            self._refresh_status()
            self.events.addItem("正在整理，先不同步。")
            return
        try:
            client = self._client()
        except (LibraryError, OSError) as exc:
            self.status.setText(str(exc))
            return
        from library_state import load_binding
        binding = load_binding()
        if not library_trial_enabled() or not self._binding_matches(binding):
            self.events.addItem("还没有绑定这个空间，没有同步，也没有发送。")
            return
        dataset_id = binding["dataset_id"]

        def work(cancel, _progress):
            from index_store import IndexStore

            store = IndexStore()
            try:
                return sync_remote(
                    client, store, self.space_id, dataset_id=dataset_id, cancel=cancel)
            finally:
                store.close()

        def done(result) -> None:
            if not result.added and not result.conflicts:
                self.events.addItem("没有新的目录记录。")
                return
            for name in result.added:
                self.events.addItem(f"记下路径（未下载正文）：{name}")
            for item in result.conflicts:
                self._ask_conflict(client, item)

        self._start_job(work, done, self.btn_sync)

    def _ask_conflict(self, client, item: dict) -> None:
        box = QMessageBox(self)
        box.setWindowTitle("内容冲突")
        box.setText(
            "同一份资料有两个版本。两份都还在资料库里，选一份作为当前内容。\n"
            + self._version_brief(client, "现在的版本", item["incumbent"])
            + "\n"
            + self._version_brief(client, "后到的版本", item["incoming"])
            + f"\n\n摘要详情：现在的 {item['incumbent']}；后到的 {item['incoming']}"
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
                item = self.cold_files.item(self.cold_files.count() - 1)
                if item is not None:
                    item.setToolTip(rel)
        finally:
            store.close()

    def _restore(self) -> None:
        current = self.cold_files.currentItem()
        if current is None:
            self.events.addItem("先在冷文件列表里选一项。")
            return
        parts = safe_rel_parts(current.text())
        if parts is None:
            self.events.addItem("这条路径不能取回。")
            return
        path = os.path.join(self.root, *parts)
        if not library_trial_enabled():
            self.events.addItem("资料库内测默认关闭，没有取回。")
            return
        from library_state import load_binding
        binding = load_binding()
        if not self._binding_matches(binding):
            self.events.addItem("还没有绑定这个空间，没有取回。")
            return
        box = QMessageBox(self)
        box.setWindowTitle("确认取回")
        box.setText(
            f"保存到：{path}\n"
            "取回的是你确认的这一版。目标若已存在，原文件会保留，不会覆盖。"
        )
        take = box.addButton("取回", QMessageBox.AcceptRole)
        box.addButton("取消", QMessageBox.RejectRole)
        box.exec()
        if box.clickedButton() != take:
            self.events.addItem("已取消取回。")
            self.btn_restore.setFocus(Qt.OtherFocusReason)
            return
        dataset_id = binding["dataset_id"]

        def work(cancel, _progress):
            from index_store import IndexStore

            client = self._client()
            store = IndexStore()
            try:
                return restore_cold_file(
                    path, root=self.root, space_id=self.space_id,
                    store=store, client=client, dataset_id=dataset_id,
                    cancel=cancel)
            finally:
                store.close()

        self._start_job(work, lambda message: self.events.addItem(message), self.btn_restore)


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
