"""跨已登记空间的查找窗口。查找不移动文件。"""

from __future__ import annotations

import os
import subprocess
import sys

from PySide6.QtCore import Qt, QThread, Signal
from PySide6.QtWidgets import (
    QDialog, QHBoxLayout, QLabel, QLineEdit, QListWidget,
    QPushButton, QVBoxLayout,
)

from index_store import IndexStore
from fit_combo import FitComboBox as QComboBox
from operation_feedback import install
from search_intent import understand
from search_session import SearchSession, locate_hit, run_lookup

PAGE_SIZE = 50


def build_scope_baseline(root, plan):
    """搜索整理的范围基准：返回 (快照, 扫描错误, 计划目录键)。

    与确认时的重扫用同一套扫描（只扫计划涉及的目录，不整盘扫描）。两边口径一致，
    目标目录里已有的文件才不会被当成「新增」。
    """
    from scanner import plan_scope_keys, rescan_snapshot_detail
    scope_dirs = sorted(plan_scope_keys(plan)[1])
    abs_dirs = [os.path.join(root, d) if d else root for d in scope_dirs]
    abs_dirs = [p for p in abs_dirs if os.path.isdir(p)]
    if not abs_dirs:
        return {}, [], scope_dirs
    snapshot, errors = rescan_snapshot_detail(root, only_paths=abs_dirs)
    return snapshot, errors, scope_dirs


class _LookupThread(QThread):
    finished_ok = Signal(int, object)

    def __init__(self, store, understood, space_ids, offset, token):
        super().__init__()
        self.store = store
        self.understood = understood
        self.space_ids = space_ids
        self.offset = offset
        self.token = token
        self.error = ""

    def run(self):
        store = IndexStore(self.store.path)
        try:
            page = run_lookup(
                store, self.understood, self.space_ids,
                limit=PAGE_SIZE, offset=self.offset)
        except Exception as exc:
            self.error = str(exc)
            page = None
        finally:
            store.close()
        self.finished_ok.emit(self.token, page)


class SearchDialog(QDialog):
    def __init__(self, parent=None, store: IndexStore | None = None):
        super().__init__(parent)
        self.setWindowTitle("搜索")
        self.resize(860, 560)
        self.store = store or IndexStore()
        self._owns_store = store is None
        self.session = SearchSession()
        self.understood = None
        self.hits = []
        self.offset = 0
        self.worker = None
        self._closing = False
        self._pending_plan = None
        self._pending_root = ""
        self.query = QLineEdit()
        self.query.setPlaceholderText("文件名、项目名，或正文里的词")
        self.summary = QLabel("只查找，不移动。尚未做语义检索。")
        self.summary.setWordWrap(True)
        self.spaces = QComboBox()
        self.index_help = QLabel()
        self.index_help.setWordWrap(True)
        self.index_setup = QPushButton("添加文件夹或建立索引")
        self.index_setup.clicked.connect(self._open_index_setup)
        self._space_specs = []
        self.status = QLabel("输入后搜索。结果按页显示，不会一次装入全部正文。")
        self.status.setWordWrap(True)
        self.results = QListWidget()
        self.results.setWordWrap(True)
        self.results.setUniformItemSizes(False)
        self.results.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.results.setTextElideMode(Qt.TextElideMode.ElideNone)
        search = QPushButton("搜索")
        more = QPushButton("下一页")
        reveal = QPushButton("定位到文件")
        organize = QPushButton("整理所选")
        confirm = QPushButton("确认移动")
        search.clicked.connect(lambda: self.start_search(0))
        more.clicked.connect(self._next_page)
        reveal.clicked.connect(self._reveal)
        organize.clicked.connect(self.prepare_organize)
        confirm.clicked.connect(self.confirm_organize)
        self.query.returnPressed.connect(lambda: self.start_search(0))
        top = QHBoxLayout()
        top.addWidget(self.query, 1)
        top.addWidget(self.spaces)
        top.addWidget(search)
        top.addWidget(more)
        actions = QHBoxLayout()
        actions.addWidget(reveal)
        actions.addWidget(organize)
        actions.addWidget(confirm)
        actions.addStretch(1)
        layout = QVBoxLayout(self)
        layout.addLayout(top)
        layout.addWidget(self.summary)
        setup_row = QHBoxLayout()
        setup_row.addWidget(self.index_help, 1)
        setup_row.addWidget(self.index_setup)
        layout.addLayout(setup_row)
        layout.addWidget(self.results, 1)
        layout.addWidget(self.status)
        layout.addLayout(actions)
        self.feedback = install(layout, self.status)
        self.spaces.currentIndexChanged.connect(self._show_index_help)
        self._load_spaces()

    def _load_spaces(self) -> None:
        """重读空间列表；顺手反映「是否已索引」，让新手知道为什么要先建索引。"""
        selected = self.spaces.currentData()
        self._space_specs = []
        self.spaces.blockSignals(True)
        try:
            self.spaces.clear()
            self.spaces.addItem("全部空间", "")
            self._space_specs = self.store.list_spaces()
            for spec in self._space_specs:
                state = "暂停" if not spec.enabled else (
                    "已索引" if spec.last_indexed_at else "未索引")
                self.spaces.addItem(f"{spec.name}（{state}）", spec.space_id)
            idx = self.spaces.findData(selected)
            if idx >= 0:
                self.spaces.setCurrentIndex(idx)
        except Exception as exc:
            self.status.setText(f"索引暂时打不开：{exc}")
        finally:
            self.spaces.blockSignals(False)
        self._show_index_help()

    def _index_hint(self) -> str:
        selected = self.spaces.currentData()
        specs = [s for s in self._space_specs
                 if not selected or s.space_id == selected]
        if not specs:
            return "还没有可搜索的文件夹。先添加文件夹，再点「刷新索引」。"
        if not any(s.enabled for s in specs):
            return "所选文件夹已暂停搜索。请在文件空间中重新启用。"
        if not any(s.enabled and s.last_indexed_at for s in specs):
            return "文件夹还未建立搜索索引。打开文件空间，选中文件夹并点「刷新索引」。"
        return ""

    def _show_index_help(self, *_):
        hint = self._index_hint()
        self.index_help.setText(hint)
        self.index_help.setVisible(bool(hint))
        self.index_setup.setVisible(bool(hint))

    def _open_index_setup(self):
        parent = self.parent()
        action = getattr(parent, "on_index_spaces", None)
        if callable(action):
            action()
            dialog = getattr(parent, "_index_dialog", None)
            if dialog is not None:
                if getattr(self, "_connected_index_dialog", None) is not dialog:
                    self._connected_index_dialog = dialog
                    dialog.finished.connect(self._reload_after_index_setup)
        else:
            from index_dialog import IndexSpacesDialog
            dialog = IndexSpacesDialog(self)
            dialog.finished.connect(self._reload_after_index_setup)
            dialog.open()

    def _reload_after_index_setup(self, *_):
        if not self._closing:
            self._load_spaces()
            if self.query.text().strip():
                self.start_search(0)

    def start_search(self, offset: int) -> None:
        self._load_spaces()
        self.offset = max(0, offset)
        token = self.session.begin()
        self.understood = understand(self.query.text())
        self.summary.setText(self.understood.summary())
        if self.understood.action == "organize":
            self.status.setText("正在搜索……这句话是整理。请先查看结果，再选择要移动的文件。")
        else:
            self.status.setText("正在搜索……")
        space_id = self.spaces.currentData()
        space_ids = [space_id] if space_id else []
        self.worker = _LookupThread(
            self.store, self.understood, space_ids, self.offset, token)
        self.worker.finished_ok.connect(self._deliver)
        self.worker.start()

    def search_blocking(self) -> None:
        """测试和需要立即看到结果时使用。仍遵守查询代次。"""
        self._load_spaces()
        self.offset = 0
        token = self.session.begin()
        self.understood = understand(self.query.text())
        self.summary.setText(self.understood.summary())
        space_id = self.spaces.currentData()
        space_ids = [space_id] if space_id else []
        page = run_lookup(
            self.store, self.understood, space_ids, limit=PAGE_SIZE, offset=0)
        self.session.deliver(token, page, self._show)

    def _deliver(self, token: int, page) -> None:
        if self._closing:
            return
        worker = self.worker
        if worker is not None and worker.error and token == self.session.generation:
            self.status.setText(f"搜索失败：{worker.error}")
            return
        self.session.deliver(token, page, self._show)

    def _show(self, page) -> None:
        if page is None:
            return
        self.hits = list(page.hits)
        self.results.clear()
        if not self.hits:
            hint = self._index_hint()
            self.results.addItem(hint or "没有匹配的文件")
            if hint:
                self.status.setText(hint)
                return
        for hit in self.hits:
            state = {
                "complete": "已索引",
                "partial": "部分索引",
                "failed": "失败",
                "unsupported": "未读取正文",
            }.get(hit.content_status, hit.content_status or hit.availability or "")
            field = {"body": "正文", "name": "文件名"}.get(hit.field, "文件")
            snippet = (hit.evidence or "").replace("\n", " ")
            if len(snippet) > 80:
                snippet = snippet[:80] + "…"
            self.results.addItem(
                f"{hit.rel_path}  [{field} {hit.location} {state}]  {snippet}")
        note = page.note or ""
        self.status.setText(
            f"本页 {len(self.hits)} 条，从第 {self.offset + 1} 条开始。{note}")

    def _next_page(self) -> None:
        if not self.hits:
            return
        self.start_search(self.offset + PAGE_SIZE)

    def current_hit(self):
        row = self.results.currentRow()
        if row < 0 or row >= len(self.hits):
            return None
        return self.hits[row]

    def _reveal(self) -> None:
        hit = self.current_hit()
        if hit is None:
            self.status.setText("先选择一条结果。")
            return
        path, reason = locate_hit(self.store, hit)
        if not path:
            self.status.setText(reason)
            return
        self.status.setText(path)
        if sys.platform == "darwin":
            subprocess.Popen(["open", "-R", path])
        elif os.name == "nt":
            subprocess.Popen(["explorer", "/select,", path])
        else:
            subprocess.Popen(["xdg-open", os.path.dirname(path)])

    def prepare_organize(self):
        from planner import DEFAULT_COURSE_RULES, MODE_BY_COURSE_THEN_TYPE, generate_plan
        from scanner import scan_directory
        from search_session import selection_plan

        self._pending_plan = None
        self._pending_snapshot = None
        hit = self.current_hit()
        if self.understood is None or self.understood.action != "organize":
            self.status.setText("当前是查找。查找不会生成移动计划。")
            return [], ["当前是查找"]
        if hit is None:
            self.status.setText("先选择要整理的文件。受保护项目即使能搜到也不会被移动。")
            return [], ["没有选择"]
        spec = self.store.get_space(hit.space_id)
        if spec is None:
            self.status.setText("空间已移除，不能整理。")
            return [], ["空间已移除"]
        chosen = {item.rel_path for item in self.hits
                  if item.space_id == hit.space_id and item.availability == "online"}
        if self.results.currentRow() >= 0:
            chosen = {hit.rel_path}
        scan = scan_directory(spec.root)
        plan = generate_plan(scan, MODE_BY_COURSE_THEN_TYPE, DEFAULT_COURSE_RULES)
        hits_by_path = {item.rel_path: item for item in self.hits}
        kept, notes = selection_plan(
            spec.root, plan, chosen, hit.space_id, hits_by_path, spec.volume_id)
        if not kept:
            self._pending_plan = None
            self._pending_root = ""
            self._pending_space_id = ""
            self._pending_snapshot = None
            self.status.setText("；".join(notes) or "没有可移动的文件")
            return kept, notes
        # 先算基准，全部成功后才发布计划与基准，避免基准失败时留下新计划配旧快照
        snapshot, scan_errors, scope_dirs = build_scope_baseline(spec.root, plan)
        self._pending_plan = plan
        self._pending_root = spec.root
        self._pending_space_id = spec.space_id
        self._pending_snapshot = snapshot
        self._pending_scope_dirs = scope_dirs
        self._pending_scan_errors = set(scan_errors)
        lines = [f"{item.file.rel_path} → {item.target_rel_path}" for item in kept]
        self.status.setText("；".join(lines + notes) or "没有可移动的文件")
        return kept, notes

    def _pending_scope_changes(self, snapshot, scope_diff, rescan_snapshot_detail,
                               scope_in_dirs, plan_scope_keys, change_affects_plan,
                               scope_key, baseline_errors=()):
        """只核对计划涉及目录：返回 (与计划相关的新增, 与计划相关的删除, 新出现的读取错误)。

        两份快照都用 scope_key 归一化后再比较：扫描时的相对路径保留磁盘大小写，
        而按计划目录重扫时用的是归一化后的目录名，不归一化就会把同一个文件判成
        「删除 + 新增」，造成误拒绝。
        """
        rels, dirs = plan_scope_keys(self._pending_plan)
        root = self._pending_root
        scope_dirs = sorted(getattr(self, "_pending_scope_dirs", None) or dirs)
        abs_dirs = []
        for d in scope_dirs:
            full = os.path.join(root, d) if d else root
            if os.path.isdir(full):
                abs_dirs.append(full)
        previous = {scope_key(k): v for k, v in snapshot.items()
                    if scope_in_dirs(k, scope_dirs)}
        if abs_dirs:
            now, errors = rescan_snapshot_detail(root, only_paths=abs_dirs)
        else:
            now, errors = {}, []
        current = {scope_key(k): v for k, v in now.items()}
        baseline = set(baseline_errors or ())
        new_errors = [e for e in errors if e not in baseline]
        added, removed, _changed = scope_diff(previous, current)
        added = [r for r in added if change_affects_plan(r, rels, dirs, added=True)]
        removed = [r for r in removed if change_affects_plan(r, rels, dirs, added=False)]
        return added, removed, new_errors

    def confirm_organize(self):
        from executor import execute_plan
        from storage import Storage
        from volume_identity import probe_volume, volumes_match

        from scanner import (rescan_snapshot_detail, scope_diff, scope_in_dirs,
                             plan_scope_keys, change_affects_plan, scope_key)

        if self._pending_plan is None or not self._pending_root:
            self.status.setText("还没有可确认的整理计划。")
            return None
        space_id = getattr(self, "_pending_space_id", "")
        spec = self.store.get_space(space_id) if space_id else None
        if spec is not None and spec.volume_id:
            current = probe_volume(self._pending_root)
            if not volumes_match(spec.volume_id, current):
                self._pending_plan = None
                self._pending_snapshot = None
                self.status.setText("当前路径不是登记时的外置盘，不能整理")
                return None
        # 范围核对（审核 P2-6）：预览之后整理空间新增或删除了文件，旧预览作废，不移动任何文件
        snapshot = getattr(self, "_pending_snapshot", None)
        if snapshot is None:
            self._pending_plan = None
            self.status.setText("没有扫描记录，无法确认范围是否变化，未移动任何文件。请重新选择后再整理。")
            return None
        try:
            added, removed, new_errors = self._pending_scope_changes(
                snapshot, scope_diff, rescan_snapshot_detail, scope_in_dirs,
                plan_scope_keys, change_affects_plan, scope_key,
                baseline_errors=getattr(self, "_pending_scan_errors", ()))
        except Exception as exc:
            # 核对本身出错：没有移动任何文件；清空待执行计划，要求重新选择
            self._pending_plan = None
            self._pending_snapshot = None
            self.status.setText(f"核对整理范围时出错（{exc}），未移动任何文件。请重新选择后再整理。")
            return None
        if new_errors:
            # 读取失败分不清「文件没了」和「暂时读不到」：保留预览，未移动任何文件，可直接重试
            self.status.setText(
                f"无法核对整理范围（{new_errors[0]}），未移动任何文件。请检查该文件夹后，重新点「整理所选」。")
            return None
        if added or removed:
            self._pending_plan = None
            self._pending_snapshot = None
            self.status.setText(
                "整理空间里与这些文件相关的内容有新增或删除，旧预览已失效，未移动任何文件。"
                "请检查后，重新点「整理所选」。")
            return None
        storage = Storage(self._pending_root)
        try:
            result = execute_plan(self._pending_plan, storage)
        finally:
            storage.close()
        self._pending_plan = None
        self._pending_snapshot = None
        detail = result.summary()
        if result.errors:
            detail += "。" + "；".join(result.errors[:3])
        if result.was_cancelled or result.errors or result.failed:
            self.status.setText(f"整理未完整完成：{detail}")
        else:
            self.status.setText(f"已移动 {result.moved} 个文件。可在历史里撤销。")
        return result

    def shutdown(self) -> None:
        self._closing = True
        worker = self.worker
        self.worker = None
        if worker is not None:
            if worker.isRunning():
                worker.wait(5000)
            worker.deleteLater()
        if self._owns_store:
            self.store.close()
            self._owns_store = False

    def closeEvent(self, event):
        self.shutdown()
        super().closeEvent(event)
