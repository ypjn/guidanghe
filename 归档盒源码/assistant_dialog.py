"""AI 文件工作台。进度和帮助读本机记录；外发必须先确认快照。"""

from __future__ import annotations

import json
import threading
import time

from PySide6.QtCore import Qt, QThread, Signal
from PySide6.QtWidgets import (
    QAbstractItemView, QCheckBox, QComboBox, QDialog, QFrame, QGridLayout,
    QHBoxLayout, QLabel, QLineEdit, QListWidget, QListWidgetItem, QPushButton,
    QSizePolicy, QSplitter, QTableWidget, QTableWidgetItem, QTextBrowser,
    QVBoxLayout, QWidget, QPlainTextEdit,
)

from ai_fallback import AiStop, chat_completion, is_local_ollama
from assistant_core import (
    AssistantReply, TurnGate, classify_intent, connection_label, handle_turn,
    model_draft, payload_from_snapshot, same_scope,
)
from assistant_tasks import (
    BUILTIN_TEMPLATES, WorkbenchStore, blank_task, blank_template, repeat_candidates,
    sanitize_text, usage_summary, usage_text,
)
from local_model import JOB_HTTP_TIMEOUT_S
from ui_theme import MUTE, PREVIEW_ACCENT, PREVIEW_INK, PREVIEW_LINE, PREVIEW_PAPER, PREVIEW_TINT

_PIPELINE = ("目标和范围", "检索与证据", "待确认", "整理草案", "绿色预览", "确认执行", "历史及撤销")
_STATE_LABELS = {
    "idle": "待开始",
    "running": "进行中",
    "waiting_confirm": "待确认",
    "succeeded": "已完成",
    "failed": "失败",
    "cancelled": "已取消",
    "expired": "已过期",
}
_EXAMPLES = (
    ("找资料", "找出当前空间里和课程有关的资料"),
    ("问选中文件", "问选中文件分别是什么"),
    ("生成整理预览", "给当前文件生成整理草案，证据不足先留在原位"),
)


class _CloudWorker(QThread):
    done = Signal(int, str)
    failed = Signal(int, str)

    def __init__(self, settings, payload, token, parent=None):
        super().__init__(parent)
        self.settings = settings
        self.payload = payload
        self.token = token
        self.cancel_event = threading.Event()

    def request_cancel(self) -> None:
        self.cancel_event.set()

    def run(self):
        if self.cancel_event.is_set():
            self.failed.emit(self.token, "已取消这次提问")
            return
        try:
            wait = JOB_HTTP_TIMEOUT_S if is_local_ollama(self.settings) else 20
            text = chat_completion(
                self.settings,
                [{"role": "user", "content": json.dumps(self.payload, ensure_ascii=False)}],
                temperature=0,
                timeout=wait,
            )
        except AiStop as exc:
            self.failed.emit(self.token, str(exc))
            return
        except Exception as exc:  # noqa: BLE001
            self.failed.emit(self.token, str(exc))
            return
        if self.cancel_event.is_set():
            self.failed.emit(self.token, "已取消这次提问")
            return
        self.done.emit(self.token, text)


class AssistantDialog(QDialog):
    def __init__(self, host):
        super().__init__(host)
        self.host = host
        self.setWindowTitle("AI 文件工作台")
        self.setAccessibleName("AI 文件工作台")
        self.setModal(False)
        self.resize(980, 700)
        self.setMinimumSize(480, 460)
        self.gate = TurnGate()
        self.store = WorkbenchStore()
        bundle = self.store.read()
        self.tasks = bundle["tasks"]
        self.templates = bundle["templates"]
        self._repeat = None
        self._memory: dict[str, str] = {}
        self._current_id = ""
        self._refs: list[dict] = []
        self._snapshot = None
        self._model_snap = None
        self._draft_snap = None
        self._draft_rows: list[dict] = []
        self._draft_version = 0
        self._worker: _CloudWorker | None = None
        self._waiting = False
        self._list_open = False
        self._selection_watched = False
        self._action = ""
        self._last_question = ""
        self._build_ui()
        self._reload_tasks()
        self._refresh_templates()
        self._refresh_usage()
        self.refresh_context()

    def _build_ui(self) -> None:
        self.setStyleSheet(
            f"QDialog {{ background:{PREVIEW_PAPER}; color:{PREVIEW_INK}; }}"
            f"QFrame#taskPane {{ background:#FFFFFF; border-right:1px solid {PREVIEW_LINE}; }}"
            f"QPushButton {{ min-height:26px; padding:3px 10px; border:1px solid {PREVIEW_LINE};"
            f" border-radius:6px; background:#FFFFFF; color:{PREVIEW_INK}; }}"
            f"QPushButton:hover {{ background:{PREVIEW_TINT}; }}"
            f"QPushButton#confirmSend {{ background:{PREVIEW_ACCENT}; color:#FFFFFF; border:none; }}"
        )
        root = QVBoxLayout(self)
        root.setContentsMargins(12, 10, 12, 10)
        root.setSpacing(8)
        head = QHBoxLayout()
        self._header = head
        title = QLabel("归档盒  /  AI 文件工作台")
        title.setStyleSheet(f"font-weight:700; font-size:16px; color:{PREVIEW_INK};")
        self.space_label = QLabel("当前空间：未选择")
        self.space_label.setMaximumWidth(220)
        self.connection_label = QLabel("连接：未连接")
        self.connection_label.setMaximumWidth(160)
        self.connection_label.setToolTip("这里显示已配置的服务商，实际连接状态以请求结果为准。")
        self.btn_demo = self._button("AI 演示（离线）", self._show_offline_demo)
        self.btn_connection = self._button("连接方式…", self._open_settings)
        self.btn_tasks = self._button("任务", self._toggle_tasks)
        context = QHBoxLayout()
        context.addWidget(title)
        context.addStretch(1)
        context.addWidget(self.space_label)
        connection = QHBoxLayout()
        connection.addWidget(self.connection_label)
        connection.addWidget(self.btn_demo)
        connection.addWidget(self.btn_connection)
        connection.addWidget(self.btn_tasks)
        head.addLayout(context, 1)
        head.addLayout(connection)
        root.addLayout(head)

        self.pipeline = QLabel("○ " + "   ○ ".join(_PIPELINE))
        self.pipeline.setWordWrap(True)
        self.pipeline.setStyleSheet(f"color:{MUTE};")
        root.addWidget(self.pipeline)

        self.splitter = QSplitter()
        self.task_panel = QFrame()
        self.task_panel.setObjectName("taskPane")
        self.task_panel.setMinimumWidth(200)
        self.task_panel.setMaximumWidth(280)
        task_lay = QVBoxLayout(self.task_panel)
        task_lay.setContentsMargins(8, 8, 8, 8)
        self.btn_new = self._button("新任务", self.new_task)
        task_lay.addWidget(self.btn_new)
        task_lay.addWidget(QLabel("最近任务"))
        self.task_list = QListWidget()
        self.task_list.setAccessibleName("最近任务")
        self.task_list.setTextElideMode(Qt.TextElideMode.ElideRight)
        self.task_list.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.task_list.currentItemChanged.connect(self._on_task_changed)
        task_lay.addWidget(self.task_list, 1)
        task_lay.addWidget(QLabel("常用任务"))
        for template in BUILTIN_TEMPLATES:
            task_lay.addWidget(self._button(
                template["title"],
                lambda _=False, item=template: self.run_template(item),
            ))
        self.template_list = QListWidget()
        self.template_list.setAccessibleName("已存常用任务")
        self.template_list.setMaximumHeight(96)
        self.template_list.setTextElideMode(Qt.TextElideMode.ElideRight)
        self.template_list.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.template_list.itemClicked.connect(self._on_template_clicked)
        task_lay.addWidget(self.template_list)
        self.btn_save_template = self._button("存为常用任务", self.save_current_template)
        self.btn_save_repeat = self._button("存下重复任务", self.save_top_repeat)
        self.btn_save_repeat.hide()
        task_lay.addWidget(self.btn_save_template)
        task_lay.addWidget(self.btn_save_repeat)
        self.usage_label = QLabel("还没有可统计的任务结果。")
        self.usage_label.setWordWrap(True)
        self.usage_label.setAccessibleName("任务记录统计")
        self.usage_label.setStyleSheet(f"color:{MUTE};")
        task_lay.addWidget(self.usage_label)
        self.splitter.addWidget(self.task_panel)

        main = QWidget()
        main_lay = QVBoxLayout(main)
        main_lay.setContentsMargins(8, 0, 0, 0)
        self.card = QLabel("任务状态会显示在这里。打开工作台不会请求模型。")
        self.card.setWordWrap(True)
        self.card.setStyleSheet(
            f"background:#FFFFFF;border:1px solid {PREVIEW_LINE};border-radius:8px;padding:8px;")
        main_lay.addWidget(self.card)
        self.transcript = QTextBrowser()
        self.transcript.setOpenLinks(False)
        self.transcript.setAccessibleName("当前任务")
        main_lay.addWidget(self.transcript, 1)
        self.hit_row = QHBoxLayout()
        main_lay.addLayout(self.hit_row)
        self.draft_table = QTableWidget(0, 7)
        self.draft_table.setHorizontalHeaderLabels(["文件", "原去向", "方向", "类别", "依据", "采用", "学期"])
        self.draft_table.horizontalHeader().moveSection(6, 3)
        self.draft_table.setAccessibleName("整理草案")
        self.draft_table.verticalHeader().setVisible(False)
        self.draft_table.setMinimumHeight(120)
        self.draft_table.hide()
        main_lay.addWidget(self.draft_table)
        self.scope_label = QLabel("")
        self.scope_label.setTextFormat(Qt.TextFormat.PlainText)
        self.scope_label.setWordWrap(True)
        main_lay.addWidget(self.scope_label)
        chip_host = QWidget()
        self.chip_row = QHBoxLayout(chip_host)
        self.chip_row.setContentsMargins(0, 0, 0, 0)
        main_lay.addWidget(chip_host)
        examples = QHBoxLayout()
        for label, prompt in _EXAMPLES:
            examples.addWidget(self._button(label, lambda _=False, text=prompt: self.start_example(text)))
        examples.addStretch(1)
        main_lay.addLayout(examples)
        tools = QHBoxLayout()
        tools.addWidget(self._button("选文件", self._pick_files))
        tools.addWidget(self._button("@", self._attach_selection))
        self.input = QLineEdit()
        self.input.setAccessibleName("任务输入")
        self.input.setPlaceholderText("输入目标，或点上面的示例。@ 引用当前选中的文件")
        self.input.returnPressed.connect(self.send)
        tools.addWidget(self.input, 1)
        self.btn_send = self._button("发送", self.send)
        tools.addWidget(self.btn_send)
        main_lay.addLayout(tools)
        self.diagnostic = QCheckBox("把脱敏诊断一并发送")
        self.diagnostic.setChecked(False)
        self.diagnostic.toggled.connect(self._on_diagnostic_toggled)
        main_lay.addWidget(self.diagnostic)
        self.btn_confirm = self._button("确认发送", self.confirm_send)
        self.btn_confirm.setObjectName("confirmSend")
        self.btn_confirm.setEnabled(False)
        self.btn_cancel = self._button("取消这次提问", self.cancel_cloud)
        self.btn_cancel.setEnabled(False)
        self.btn_adopt = self._button("采纳到本次预览", self._adopt)
        self.btn_adopt.setEnabled(False)
        self.btn_withdraw = self._button("撤回草案", self._withdraw)
        self.btn_withdraw.setEnabled(False)
        self.btn_preview = self._button("查看整理预览", self._show_preview)
        self.btn_execute = self._button("确认执行", self._execute)
        self.btn_undo = self._button("从历史撤销", self._undo)
        self.btn_action = self._button("打开对应步骤", self._run_action)
        self.btn_action.setEnabled(False)
        self._action_buttons = (
            self.btn_confirm, self.btn_cancel, self.btn_adopt, self.btn_withdraw,
            self.btn_preview, self.btn_execute, self.btn_undo, self.btn_action,
        )
        self.action_grid = QGridLayout()
        self.action_grid.setHorizontalSpacing(6)
        self.action_grid.setVerticalSpacing(6)
        main_lay.addLayout(self.action_grid)
        self.details = QPlainTextEdit()
        self.details.setReadOnly(True)
        self.details.setAccessibleName("开发详情")
        self.details.setMaximumHeight(90)
        self.details.hide()
        self.btn_details = QCheckBox("开发详情")
        self.btn_details.toggled.connect(self.details.setVisible)
        main_lay.addWidget(self.btn_details)
        main_lay.addWidget(self.details)
        self.status = QLabel("本地查找、状态和草案不需要 Key。")
        self.status.setWordWrap(True)
        main_lay.addWidget(self.status)
        self.splitter.addWidget(main)
        self.splitter.setStretchFactor(0, 0)
        self.splitter.setStretchFactor(1, 1)
        self.splitter.setSizes([240, 720])
        main.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self.draft_table.setMinimumWidth(0)
        self.draft_table.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        root.addWidget(self.splitter, 1)
        self._apply_width()

    def _button(self, text: str, slot) -> QPushButton:
        button = QPushButton(text)
        button.setAutoDefault(False)
        button.setDefault(False)
        button.setAccessibleName(text)
        button.setCursor(Qt.CursorShape.PointingHandCursor)
        button.clicked.connect(slot)
        return button

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._apply_width()

    def _apply_width(self) -> None:
        narrow = self.width() < 760
        self._header.setDirection(
            QHBoxLayout.Direction.TopToBottom if narrow else QHBoxLayout.Direction.LeftToRight)
        self.btn_tasks.setVisible(narrow)
        self.task_panel.setVisible(not narrow or self._list_open)
        self._layout_actions(2 if narrow else 4)
        if not narrow:
            total = self.splitter.width() or self.width()
            self.splitter.setSizes([240, max(1, total - 240)])

    def _layout_actions(self, columns: int) -> None:
        if getattr(self, "_action_columns", None) == columns:
            return
        self._action_columns = columns
        while self.action_grid.count():
            self.action_grid.takeAt(0)
        for index, button in enumerate(self._action_buttons):
            self.action_grid.addWidget(button, index // columns, index % columns)

    def _toggle_tasks(self) -> None:
        self._list_open = not self._list_open
        self._apply_width()

    def showEvent(self, event):
        self._watch_selection()
        self.refresh_context()
        super().showEvent(event)

    def closeEvent(self, event):
        self.invalidate_pending("已经停止等待。若服务仍在处理，回来的结果不会采用。")
        self._persist()
        super().closeEvent(event)

    def refresh_context(self) -> None:
        space = "未选择"
        provider = "未连接"
        if hasattr(self.host, "assistant_space_label"):
            space = self.host.assistant_space_label() or "未选择"
        if hasattr(self.host, "assistant_connection_label"):
            provider = self.host.assistant_connection_label()
        elif hasattr(self.host, "assistant_settings"):
            provider = connection_label(self.host.assistant_settings())
        self.space_label.setText(self.space_label.fontMetrics().elidedText(
            f"当前空间：{space}", Qt.TextElideMode.ElideMiddle, 220))
        self.connection_label.setText(self.connection_label.fontMetrics().elidedText(
            f"连接：{provider}", Qt.TextElideMode.ElideMiddle, 160))
        self.refresh_status()

    def refresh_status(self) -> None:
        from task_status import render_status
        view = self.host.task.ledger.view()
        head, detail = render_status(view, time.monotonic())
        self.card.setText(head + ("\n" + detail if detail else ""))

    def new_task(self) -> None:
        if self._waiting:
            self.cancel_cloud()
        self._current_id = ""
        self.transcript.clear()
        self._clear_draft()
        self._snapshot = None
        self.btn_confirm.setEnabled(False)
        self._refs = []
        self._rebuild_chips()
        self._clear_hits()
        self.task_list.setCurrentItem(None)
        self.status.setText("新任务。可以找资料、问选中文件，或生成整理草案。")

    def start_example(self, text: str) -> None:
        self.input.setText(text)
        self.send()

    def start_review_pending(self) -> None:
        pending = []
        if hasattr(self.host, "assistant_pending_files"):
            pending = self.host.assistant_pending_files()
        self._refs = [dict(item) for item in pending]
        self._rebuild_chips()
        if not self._refs:
            self.status.setText("当前预览里没有待定文件。")
            return
        self.input.setText("复核待定项，证据不足先留在原位")
        self.send()

    def send(self) -> None:
        text = self.input.text().strip()
        if text.startswith("@"):
            self._attach_selection()
            text = text[1:].strip()
        if not text:
            return
        if self._waiting:
            self.status.setText("正在等模型回复。如需另提问题，请先点「取消这次提问」。")
            return
        self.input.clear()
        self._last_question = text
        self._ensure_task(text)
        self._append("我", text)
        self.refresh_status()
        intent = classify_intent(text)
        if intent in {"classify", "draft"}:
            self._draft_version += 1
            self._clear_draft()
        files = self._scope_files()
        excerpts = []
        if intent in {"ask", "classify", "draft"} and hasattr(self.host, "assistant_excerpts"):
            excerpts = self.host.assistant_excerpts(files)
            by_id = {item.get("file_id"): item for item in excerpts}
            for item in files:
                extra = by_id.get(item.get("file_id")) or {}
                if extra.get("excerpt") and not item.get("excerpt"):
                    item["excerpt"] = extra.get("excerpt")
        catalog = self.host.assistant_catalog() if hasattr(self.host, "assistant_catalog") else []
        names = self.host.assistant_scan_names() if hasattr(self.host, "assistant_scan_names") else []
        store = None
        texts = None
        started = time.perf_counter()
        if intent == "search" and hasattr(self.host, "assistant_index_store"):
            store = self.host.assistant_index_store()
        if intent == "search" and hasattr(self.host, "assistant_preview_texts"):
            texts = self.host.assistant_preview_texts()
        head, detail = (self.card.text().split("\n", 1) + [""])[:2]
        try:
            reply = handle_turn(
                text,
                status_text=head,
                status_detail=detail,
                space_id=self.host.assistant_space_id() if hasattr(self.host, "assistant_space_id") else "",
                files=files,
                confirmed=False,
                include_diagnostic=False,
                store=store,
                names=names,
                excerpts=excerpts,
                catalog=catalog,
                texts=texts,
            )
        finally:
            if store is not None:
                store.close()
        self._show_local(reply, elapsed_ms=int((time.perf_counter() - started) * 1000))
        if intent not in {"general", "classify", "ask", "draft"}:
            self.status.setText(reply.text.split("\n", 1)[0])
        if intent in {"general", "classify", "ask", "draft"}:
            self._arm_confirm(text)
        else:
            self._snapshot = None
            self.btn_confirm.setEnabled(False)

    def confirm_send(self) -> None:
        snap = self._snapshot
        if snap is None:
            self.status.setText("还没有待确认的发送。")
            return
        typed = self.input.text().strip()
        if typed and typed != snap.question:
            self._snapshot = self._capture(typed)
            self._show_snapshot(self._snapshot, changed=True)
            self.status.setText("问题已经变了，请重新确认。这次没有发送。")
            return
        current = self._capture(snap.question)
        if current != snap:
            self._snapshot = current
            self._show_snapshot(current, changed=True)
            self.status.setText("范围已经变化，请重新确认。这次没有发送。")
            return
        settings = self.host.assistant_settings() if hasattr(self.host, "assistant_settings") else None
        if settings is None or not getattr(settings, "ready", lambda: False)():
            self.status.setText("还没有可用的 AI 连接。本地查找、状态和草案仍然可以用。")
            return
        diagnostic = ""
        if snap.diagnostic and hasattr(self.host, "task_diagnostic"):
            diagnostic = self.host.task_diagnostic()
        try:
            payload = payload_from_snapshot(snap, diagnostic)
        except ValueError as exc:
            self.status.setText(f"{exc}。这次没有发送。")
            return
        self._snapshot = None
        self.btn_confirm.setEnabled(False)
        binding = self.host.assistant_binding() if hasattr(self.host, "assistant_binding") else {
            "space_id": snap.space_id,
            "config_version": snap.config_version,
            "plan_seq": snap.plan_seq,
            "plan_revision": snap.plan_revision,
            "connection_id": snap.connection_id,
        }
        token = self.gate.begin(
            binding["space_id"], binding["config_version"], binding["plan_seq"],
            binding["plan_revision"], binding["connection_id"])
        self._model_snap = snap if "response_format" in payload else None
        self._waiting = True
        self.btn_cancel.setEnabled(True)
        self.status.setText("正在等待模型。本地任务状态仍然可以查看。")
        self._mark("待确认", "succeeded", "用户确认了本次发送范围", 0)
        worker = _CloudWorker(settings, payload, token, None)
        self._worker = worker
        jobs = getattr(self.host, "_assistant_jobs", None)
        if jobs is not None:
            jobs.adopt(worker)
        elif self.host is not None:
            worker.setParent(self.host)
        worker.done.connect(self._on_cloud)
        worker.failed.connect(self._on_cloud_failed)
        worker.start()
        self._set_state("running")

    def cancel_cloud(self) -> None:
        worker = self._worker
        if worker is not None:
            worker.request_cancel()
        self.gate.expire()
        self._model_snap = None
        self._waiting = False
        self.btn_cancel.setEnabled(False)
        self.status.setText("已取消这次提问。迟到的回复会被忽略。")
        self._set_state("cancelled")
        self._mark("待确认", "cancelled", "用户取消，不等待这次回复", 0)

    def invalidate_pending(self, reason: str) -> None:
        self.gate.expire()
        self._model_snap = None
        self._snapshot = None
        self._draft_snap = None
        self.btn_confirm.setEnabled(False)
        self.btn_adopt.setEnabled(False)
        self.btn_cancel.setEnabled(False)
        self._waiting = False
        if reason:
            self.status.setText(reason)
        task = self._current()
        if task is not None and task.get("state") in {"running", "waiting_confirm"}:
            self._set_state("expired")

    def _on_cloud(self, token: int, text: str) -> None:
        if token != self.gate.token:
            return
        snap, self._model_snap = self._model_snap, None
        self.btn_cancel.setEnabled(False)
        binding = self._binding_now()
        if not self._waiting or not self.gate.accept(
            token, binding["space_id"], binding["config_version"],
            binding["plan_seq"], binding["plan_revision"], binding["connection_id"],
        ):
            if self._waiting:
                self._waiting = False
                self.status.setText("这条回复已经过期，没有采用。")
                self._set_state("expired")
            return
        self._waiting = False
        if snap is not None:
            self._review_model_reply(snap, text)
            return
        self.status.setText("已完成。模型回复不会直接移动文件。")
        self._append("AI 建议", text)
        self._mark("检索与证据", "succeeded", "模型回复已显示，采纳前还要再核对", 0)
        self._set_state("succeeded")
        self._summary("模型已回复。结果只在本次任务里查看，不会自动采纳。")

    def _review_model_reply(self, snap, text: str) -> None:
        if snap != self._capture(snap.question) or self._count_draft_edits():
            self.status.setText("范围或草案已变化，保留你的修改。模型回复没有写入预览。")
            self._set_state("expired")
            return
        try:
            rows = model_draft(text, snap)
        except ValueError:
            note = "模型未返回可核对的分类建议。已保留原草案，你可以手动修改。"
            self.status.setText(note)
            self._append("助手", note)
            self._set_state("failed")
            self._mark("检索与证据", "failed", "无法核对模型建议，预览没有改动", 0)
            return
        if not rows:
            self.status.setText("模型没有提出新建议。原草案和预览均未改动。")
            self._set_state("succeeded")
            return
        self._draft_rows = rows
        self._draft_snap = snap
        self._fill_draft(rows, source="模型建议")
        self.btn_adopt.setEnabled(True)
        self.btn_withdraw.setEnabled(True)
        count = len(rows)
        note = (f"模型对 {len(snap.files)} 个文件给出 {count} 条建议。"
                "请核对后勾选「采用」，再点「采纳到本次预览」。文件还没移动。")
        self.scope_label.setText(note)
        self.scope_label.setToolTip("")
        self.status.setText("模型建议默认不勾选。课程需要填写学期，待定项保留原方案。")
        self._append("模型建议", note)
        self._mark("整理草案", "succeeded", "模型建议待核对，预览没有改动", 0)
        self._set_state("succeeded")
        self._summary(f"收到 {count} 条模型建议，尚未采纳。")

    def _on_cloud_failed(self, token: int, message: str) -> None:
        if token != self.gate.token:
            return
        self._model_snap = None
        self.btn_cancel.setEnabled(False)
        binding = self._binding_now()
        if not self._waiting or not self.gate.accept(
            token, binding["space_id"], binding["config_version"],
            binding["plan_seq"], binding["plan_revision"], binding["connection_id"],
        ):
            if self._waiting:
                self._waiting = False
                self.status.setText("过期的失败回复已忽略。")
                self._set_state("expired")
            return
        self._waiting = False
        self.status.setText("失败。" + (message or "请求失败"))
        self._append("助手", message or "请求失败")
        self._set_state("failed")
        self._mark("待确认", "failed", "请求没有完成", 0)

    def _show_local(self, reply: AssistantReply, elapsed_ms: int = 0) -> None:
        self._append("助手", reply.text)
        self._action = reply.action
        self.btn_action.setEnabled(bool(reply.action))
        if reply.intent == "search":
            self._show_hits(reply.hits)
            self._mark("检索与证据", "succeeded", "只查了当前空间", elapsed_ms)
            self._summary(reply.text.split("\n", 1)[0])
        elif reply.intent in {"classify", "draft"} and reply.suggestions:
            self._draft_rows = reply.suggestions
            self._fill_draft(reply.suggestions)
            self._draft_snap = self._capture(self._last_question)
            self.btn_adopt.setEnabled(True)
            self.btn_withdraw.setEnabled(True)
            self._mark("整理草案", "succeeded", "草案还没有写入预览", elapsed_ms)
            pending = sum(1 for row in reply.suggestions if row.get("pending"))
            self._summary(f"草案 {len(reply.suggestions)} 条，待确认 {pending} 条。")
        elif reply.intent == "ask":
            self._mark("检索与证据", "succeeded", "只读了当前引用的文件", elapsed_ms)
            self._summary("已根据当前引用说明，没有外发。")
        elif reply.intent == "status":
            self._mark("目标和范围", "succeeded", "读了本机任务记录", elapsed_ms)
            self._summary("已显示本机任务状态。")
        elif reply.intent == "help":
            self._mark("目标和范围", "succeeded", "打开的是本机说明", elapsed_ms)
            self._summary(reply.text.split("\n", 1)[0])
        else:
            self._mark("目标和范围", "succeeded", "还没有外发", elapsed_ms)
        self._set_state("succeeded" if reply.intent != "general" else "waiting_confirm")

    def _arm_confirm(self, question: str) -> None:
        self._snapshot = self._capture(question)
        self._show_snapshot(self._snapshot, changed=False)
        self.btn_confirm.setEnabled(True)
        if self._draft_snap is not None and self._draft_snap == self._snapshot:
            self.status.setText("当前是本地草案，可直接核对。需要模型建议时再点「确认发送」。")
        else:
            self.status.setText("还没有发送。核对范围后点「确认发送」。回车只是提交问题。")
        self._set_state("waiting_confirm")

    def _show_snapshot(self, snap, changed: bool) -> None:
        self.scope_label.setToolTip("")
        if not snap.files:
            body = "这次没有引用文件。确认后只发送这句话。"
        else:
            lines = [f"确认后发送问题和 {len(snap.files)} 个文件的相对路径、文件名、大小与当前目标，不发正文。"]
            detail = [f"· {item.rel_path}（{item.size} 字节）→ {item.target or '原位'}" for item in snap.files]
            lines.extend(detail[:3])
            if len(detail) > 3:
                lines.append("完整清单见上方对话。")
                self._append("待确认的文件", "\n".join(detail))
            if snap.diagnostic:
                lines.append("已勾选同时发送脱敏诊断。")
            body = "\n".join(lines)
        if changed:
            body = "范围已经和上次列出的不一样。\n" + body
        where = self.connection_label.text().replace("连接：", "") or "未连接"
        body += f"\n发送目标：{where}。不会写入长期偏好，也不会直接移动文件。"
        self.scope_label.setText(body)

    def _capture(self, question: str):
        from assistant_core import SendSnapshot, stamp_files
        binding = self._binding_now()
        return SendSnapshot(
            space_id=binding["space_id"],
            plan_seq=int(binding["plan_seq"]),
            plan_revision=int(binding["plan_revision"]),
            config_version=int(binding["config_version"]),
            connection_id=binding["connection_id"],
            question=question,
            diagnostic=self.diagnostic.isChecked(),
            files=stamp_files(self._scope_files(), binding["space_id"]),
            draft_version=self._draft_version,
        )

    def _binding_now(self) -> dict:
        if hasattr(self.host, "assistant_binding"):
            return self.host.assistant_binding()
        return {
            "space_id": "",
            "plan_seq": 0,
            "plan_revision": 0,
            "config_version": 0,
            "connection_id": "none",
        }

    def _scope_files(self) -> list[dict]:
        if self._refs:
            return [dict(item) for item in self._refs]
        if hasattr(self.host, "assistant_files"):
            return [dict(item) for item in self.host.assistant_files()]
        return []

    def run_template(self, template: dict) -> None:
        """按保存的说法重跑。文件只取当前预览，不带上次清单。"""
        request = str(template.get("request") or "").strip()
        if not request:
            self.status.setText("这个常用任务没有可重复的说法。")
            return
        self.new_task()
        self._ensure_task(request)
        kind = str(template.get("kind") or "draft")
        binding = self._binding_now()
        scope_id = str(template.get("scope_space_id") or "")
        mismatch = bool(scope_id) and scope_id != str(binding.get("space_id") or "")
        files = self.host.assistant_candidate_files() if hasattr(self.host, "assistant_candidate_files") else []
        pending = self.host.assistant_pending_files() if hasattr(self.host, "assistant_pending_files") else []
        chosen = pending if kind == "review" else files if kind == "space" else []
        shown = [dict(item) for item in chosen[:30]]
        self._refs = shown
        self._rebuild_chips()
        names = "、".join(str(item.get("name") or item.get("rel_path") or "") for item in shown[:6])
        note = f"常用任务「{template.get('title') or '常用任务'}」适用于{template.get('scope_label') or '当前空间'}。"
        if mismatch:
            note += "当前空间和保存时不同，没有沿用上次的文件。"
        note += f"这次看到 {len(files)} 个文件，待定 {len(pending)} 个。"
        if kind in {"space", "review"} and names:
            note += f"这次范围：{names}。"
        extra = len(chosen) - len(shown)
        if extra > 0:
            note += f"另有 {extra} 个没有放进这次范围。"
        note += "没有沿用以前的文件清单。"
        if kind == "ask":
            self.input.setText(request)
            self._append("助手", note + "问文件前请先选中这次的文件。没有自动发送。")
            self.status.setText("问文件前先选中这次的文件，再点发送。")
            self._summary("常用任务已填好，还没有发送。")
            return
        if kind in {"space", "review"} and not shown:
            self._append("助手", note + "当前没有可纳入的文件，没有发送，也没有改预览。")
            self.status.setText("当前预览里没有能纳入这次常用任务的文件。")
            self._summary("常用任务没有找到这次的文件。")
            return
        self.input.setText(request)
        self.send()
        self._append("助手", note)

    def save_current_template(self) -> None:
        task = self._current()
        if task is None:
            self.status.setText("先完成一次能说明白的任务，再存成常用任务。")
            return
        self._save_template(
            title=str(task.get("title") or ""),
            request=str(task.get("request") or ""),
            space_id=str(task.get("space_id") or ""),
            space_label=str(task.get("space_label") or ""),
            state=str(task.get("state") or ""),
        )

    def save_top_repeat(self) -> None:
        item = self._repeat
        if not item:
            self.status.setText("还没有重复出现、可以解释的任务。")
            return
        self._save_template(
            title=str(item.get("title") or ""),
            request=str(item.get("request") or ""),
            space_id=str(item.get("space_id") or ""),
            space_label=str(item.get("space_label") or ""),
            state="succeeded",
        )

    def _save_template(self, *, title: str, request: str, space_id: str, space_label: str, state: str) -> None:
        cleaned = sanitize_text(request)
        if not cleaned:
            self.status.setText("先完成一次能说明白的任务，再存成常用任务。")
            return
        if state not in {"succeeded", "waiting_confirm"}:
            self.status.setText("这次还没有可解释的结果，先不保存。")
            return
        intent = classify_intent(cleaned)
        if intent not in {"search", "ask", "draft", "classify"}:
            self.status.setText("找资料、对照文件或整理草案可以存成常用任务。这句话先不保存。")
            return
        if "复核" in cleaned or "待定" in cleaned:
            kind = "review"
        elif intent in {"draft", "classify"}:
            kind = "space"
        elif intent == "ask":
            kind = "ask"
        else:
            kind = "search"
        for existing in self.templates:
            if existing.get("request") == cleaned and str(existing.get("scope_space_id") or "") == space_id:
                self.status.setText("这个空间里已经有同样的常用任务。")
                self._refresh_usage()
                return
        self.templates.insert(0, blank_template(
            title, cleaned, scope_space_id=space_id, scope_label=space_label, kind=kind,
        ))
        self._refresh_templates()
        self._persist()
        self.status.setText("已存成常用任务。下次运行会按当时的文件重新列出来。")

    def _on_template_clicked(self, item) -> None:
        template_id = item.data(Qt.ItemDataRole.UserRole)
        for template in self.templates:
            if template.get("id") == template_id:
                self.run_template(template)
                return

    def _refresh_templates(self) -> None:
        self.template_list.blockSignals(True)
        self.template_list.clear()
        for template in self.templates:
            row = QListWidgetItem(template.get("title") or "常用任务")
            row.setData(Qt.ItemDataRole.UserRole, template.get("id"))
            row.setToolTip(template.get("scope_label") or "")
            self.template_list.addItem(row)
        self.template_list.blockSignals(False)

    def _refresh_usage(self) -> None:
        text = usage_text(usage_summary(self.tasks))
        explainable = {"search", "ask", "draft", "classify"}
        repeats = [
            item for item in repeat_candidates(self.tasks, self.templates)
            if classify_intent(item["request"]) in explainable
        ]
        self._repeat = repeats[0] if repeats else None
        if self._repeat:
            title = sanitize_text(self._repeat.get("title") or "", 12)
            self.btn_save_repeat.setText(f"存下「{title}」")
            self.btn_save_repeat.setVisible(True)
            text += f" 「{title}」出现了 {self._repeat['count']} 次，可以存成常用任务。"
        else:
            self.btn_save_repeat.setVisible(False)
        self.usage_label.setText(text)

    def _adopt(self) -> None:
        self._remember_edits(self._count_draft_edits())
        snap = self._draft_snap
        if snap is None or not self._draft_rows:
            self.status.setText("没有可采纳的草案。")
            return
        current = self._capture(snap.question)
        if not same_scope(current, snap):
            self.btn_adopt.setEnabled(False)
            self.status.setText("范围或预览已经变了，这份草案不能采纳。")
            return
        suggestions = self._read_draft()
        if not suggestions:
            self.status.setText("请勾选要采用的建议并选择方向。待定项不会写入预览。")
            return
        binding = {
            "space_id": snap.space_id,
            "plan_seq": snap.plan_seq,
            "plan_revision": snap.plan_revision,
            "config_version": snap.config_version,
            "connection_id": snap.connection_id,
            "draft_version": snap.draft_version,
            "files": [
                {
                    "file_id": item.file_id,
                    "rel_path": item.rel_path,
                    "size": item.size,
                    "mtime_ns": item.mtime_ns,
                    "space_id": item.space_id,
                }
                for item in snap.files
            ],
        }
        note = "当前没有可编辑的预览。"
        if hasattr(self.host, "assistant_adopt"):
            note = self.host.assistant_adopt(suggestions, binding)
        self._append("助手", note)
        self.status.setText(note)
        if self._binding_now()["plan_revision"] == snap.plan_revision:
            self._mark("绿色预览", "failed", "请核对方向、学期和类别后重试", 0)
            return
        self.btn_adopt.setEnabled(False)
        self.btn_confirm.setEnabled(False)
        self.btn_withdraw.setEnabled(False)
        self._snapshot = None
        self.scope_label.setText(note)
        self._draft_version += 1
        self._draft_snap = None
        self._mark("绿色预览", "succeeded", "采纳结果以预览里的实际去向为准", 0)
        self._summary(sanitize_text(note, 80))

    def _count_draft_edits(self) -> int:
        edits = 0
        for index, row in enumerate(self._draft_rows):
            direction = self.draft_table.cellWidget(index, 2)
            category = self.draft_table.cellWidget(index, 3)
            semester = self.draft_table.cellWidget(index, 6)
            if isinstance(semester, QLineEdit) and semester.text().strip() != str(row.get("semester") or ""):
                edits += 1
            adopt = self.draft_table.cellWidget(index, 5)
            original_direction = row.get("direction") if row.get("direction") in {"课程", "竞赛", "项目", "校园事务", "待定"} else "待定"
            if isinstance(direction, QComboBox) and direction.currentText() != original_direction:
                edits += 1
            if isinstance(category, QLineEdit) and category.text().strip() != str(row.get("category") or ""):
                edits += 1
            if isinstance(adopt, QCheckBox) and adopt.isChecked() != bool(row.get("adopt")):
                edits += 1
        return edits

    def _remember_edits(self, count: int) -> None:
        task = self._current()
        if task is None or count <= 0:
            return
        task["manual_edits"] = int(task.get("manual_edits") or 0) + count
        self._persist()

    def _withdraw(self) -> None:
        if self._waiting:
            self.cancel_cloud()
        self._snapshot = None
        self.btn_confirm.setEnabled(False)
        self._draft_version += 1
        self.scope_label.clear()
        if self._draft_rows:
            self._remember_edits(1)
        self._clear_draft()
        self.status.setText("草案已撤回。预览没有改动。")
        self._mark("整理草案", "cancelled", "用户撤回，没有写入预览", 0)
        self._summary("草案已撤回。")

    def _read_draft(self) -> list[dict]:
        chosen = []
        for row_index, row in enumerate(self._draft_rows):
            adopt = self.draft_table.cellWidget(row_index, 5)
            direction = self.draft_table.cellWidget(row_index, 2)
            category = self.draft_table.cellWidget(row_index, 3)
            semester = self.draft_table.cellWidget(row_index, 6)
            use = bool(adopt.isChecked()) if isinstance(adopt, QCheckBox) else False
            direction_text = direction.currentText() if isinstance(direction, QComboBox) else row.get("direction")
            category_text = category.text().strip() if isinstance(category, QLineEdit) else row.get("category")
            if not use or direction_text in {"", "待定"}:
                continue
            chosen.append({
                "file_id": row.get("file_id"),
                "direction": direction_text,
                "semester": semester.text().strip() if isinstance(semester, QLineEdit) else "",
                "category": category_text,
                "inner_path": row.get("inner_path") or "",
                "reason": row.get("basis") or "",
            })
        return chosen

    def _fill_draft(self, rows: list[dict], source: str = "本地草案") -> None:
        from assistant_core import ALLOWED_DIRECTIONS
        self.draft_table.setAccessibleName(source)
        self.draft_table.horizontalHeaderItem(0).setText(f"{source} · 文件")
        self.draft_table.show()
        self.draft_table.setRowCount(len(rows))
        for index, row in enumerate(rows):
            name = QTableWidgetItem(str(row.get("source") or row.get("name") or ""))
            name.setToolTip(name.text())
            name.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable)
            original = QTableWidgetItem(str(row.get("original") or ""))
            original.setFlags(Qt.ItemFlag.ItemIsEnabled)
            basis = QTableWidgetItem(str(row.get("basis") or ""))
            basis.setToolTip(basis.text())
            basis.setFlags(Qt.ItemFlag.ItemIsEnabled)
            self.draft_table.setItem(index, 0, name)
            self.draft_table.setItem(index, 1, original)
            combo = QComboBox()
            for direction in ALLOWED_DIRECTIONS:
                combo.addItem(direction)
            current = row.get("direction") if row.get("direction") in ALLOWED_DIRECTIONS else "待定"
            combo.setCurrentText(current)
            self.draft_table.setCellWidget(index, 2, combo)
            category = QLineEdit(str(row.get("category") or ""))
            category.setAccessibleName(f"{row.get('name') or '文件'} 的建议类别")
            self.draft_table.setCellWidget(index, 3, category)
            semester = QLineEdit(str(row.get("semester") or ""))
            semester.setPlaceholderText("课程必填")
            semester.setAccessibleName(f"{row.get('name') or '文件'} 的学期")
            self.draft_table.setCellWidget(index, 6, semester)
            self.draft_table.setItem(index, 4, basis)
            use = QCheckBox()
            use.setChecked(bool(row.get("adopt")))
            use.setAccessibleName(f"采用 {row.get('name') or ''}")
            self.draft_table.setCellWidget(index, 5, use)
        self.draft_table.resizeColumnsToContents()
        for col, width in ((0, 155), (1, 140), (3, 105), (4, 155), (6, 96)):
            self.draft_table.setColumnWidth(col, width)

    def _clear_draft(self) -> None:
        self._draft_rows = []
        self._draft_snap = None
        self.draft_table.setRowCount(0)
        self.draft_table.hide()
        self.btn_adopt.setEnabled(False)
        self.btn_withdraw.setEnabled(False)

    def _clear_hits(self) -> None:
        while self.hit_row.count():
            item = self.hit_row.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.deleteLater()

    def _show_hits(self, hits: list[dict]) -> None:
        self._clear_hits()
        for hit in hits or []:
            rel = hit.get("rel_path") or ""
            label = hit.get("name") or rel
            button = self._button(f"打开 {label}", lambda _=False, path=rel: self._reveal(path))
            self.hit_row.addWidget(button)
        self.hit_row.addStretch(1)

    def _reveal(self, rel_path: str) -> None:
        if hasattr(self.host, "assistant_reveal"):
            self.status.setText(self.host.assistant_reveal(rel_path))

    def _pick_files(self) -> None:
        files = []
        if hasattr(self.host, "assistant_candidate_files"):
            files = self.host.assistant_candidate_files()
        if not files:
            self.status.setText("当前预览里没有可选文件。先扫描并生成预览。")
            return
        dialog = QDialog(self)
        dialog.setWindowTitle("选择要引用的文件")
        dialog.resize(420, 360)
        listing = QListWidget()
        listing.setSelectionMode(QAbstractItemView.SelectionMode.MultiSelection)
        for item in files:
            row = QListWidgetItem(item.get("name") or item.get("file_id") or "")
            row.setData(Qt.ItemDataRole.UserRole, item.get("file_id"))
            listing.addItem(row)
        ok = self._button("引用这些文件", dialog.accept)
        lay = QVBoxLayout(dialog)
        lay.addWidget(QLabel("只引用当前预览里的文件。"))
        lay.addWidget(listing, 1)
        lay.addWidget(ok)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        chosen = set()
        for index in range(listing.count()):
            item = listing.item(index)
            if item.isSelected():
                chosen.add(item.data(Qt.ItemDataRole.UserRole))
        self._refs = [dict(item) for item in files if item.get("file_id") in chosen]
        self._rebuild_chips()
        self._drop_pending_confirm("引用变了，")

    def _attach_selection(self) -> None:
        selected = self.host.assistant_files() if hasattr(self.host, "assistant_files") else []
        if not selected:
            self.status.setText("预览里还没有选中文件。")
            return
        self._refs = [dict(item) for item in selected]
        self._rebuild_chips()
        self._drop_pending_confirm("引用变了，")

    def _rebuild_chips(self) -> None:
        while self.chip_row.count():
            item = self.chip_row.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.deleteLater()
        for ref in self._refs:
            file_id = ref.get("file_id")
            button = self._button(
                "× " + str(ref.get("name") or file_id),
                lambda _=False, fid=file_id: self._remove_ref(fid),
            )
            button.setAccessibleName("移除引用 " + str(ref.get("name") or file_id))
            self.chip_row.addWidget(button)
        self.chip_row.addStretch(1)
        task = self._current()
        if task is not None:
            task["refs"] = [
                {"file_id": item.get("file_id"), "rel_path": item.get("rel_path"), "name": item.get("name")}
                for item in self._refs
            ]
            self._persist()

    def _remove_ref(self, file_id: str) -> None:
        self._refs = [item for item in self._refs if item.get("file_id") != file_id]
        self._rebuild_chips()
        self._drop_pending_confirm("引用变了，")

    def _drop_pending_confirm(self, reason: str) -> None:
        self._snapshot = None
        self._draft_snap = None
        self.btn_confirm.setEnabled(False)
        self.btn_adopt.setEnabled(False)
        self.status.setText(reason + "请重新确认。这次没有发送，也没有改预览。")

    def _on_diagnostic_toggled(self, *_args) -> None:
        if self._snapshot is None:
            return
        self._snapshot = None
        self.btn_confirm.setEnabled(False)
        self.status.setText("诊断勾选变了，请重新确认。这次没有发送。")

    def _on_selection_changed(self, *_args) -> None:
        if self._refs or self._snapshot is None:
            return
        self._drop_pending_confirm("选中的文件变了，")

    def _watch_selection(self) -> None:
        table = getattr(self.host, "table", None)
        if table is None or self._selection_watched:
            return
        model = table.selectionModel()
        if model is None:
            return
        model.selectionChanged.connect(self._on_selection_changed)
        self._selection_watched = True

    def _show_offline_demo(self) -> None:
        from ai_guide import show_offline_demo
        show_offline_demo(self)

    def _open_settings(self) -> None:
        if hasattr(self.host, "on_ai_settings"):
            self.host.on_ai_settings()
        self.refresh_context()

    def _show_preview(self) -> None:
        self._mark("绿色预览", "succeeded", "回到当前预览", 0)
        if hasattr(self.host, "assistant_show_preview"):
            self.status.setText(self.host.assistant_show_preview())

    def _execute(self) -> None:
        self._mark("确认执行", "succeeded", "打开现有整理确认，文件还没移动", 0)
        self.status.setText("接下来用原来的整理确认。取消就什么都不移动。")
        if hasattr(self.host, "on_execute"):
            self.host.on_execute()

    def note_recovery(self, text: str) -> None:
        task = self._current()
        if task is None:
            return
        task["recovery"] = sanitize_text(text, 120)
        self._persist()

    def _undo(self) -> None:
        self._mark("历史及撤销", "succeeded", "打开现有撤销确认", 0)
        self.note_recovery("已打开现有撤销确认。文件是否回到原处，以那个窗口的结果为准。")
        self.status.setText("撤销走现有历史。若批次被中断，按窗口里的提示先核对恢复。")
        if hasattr(self.host, "on_undo"):
            self.host.on_undo()

    def _run_action(self) -> None:
        if self._action and hasattr(self.host, "assistant_navigate"):
            self.host.assistant_navigate(self._action)

    def _ensure_task(self, text: str) -> None:
        if not self._current_id:
            binding = self._binding_now()
            task = blank_task(
                text,
                space_id=binding["space_id"],
                space_label=self.space_label.text().replace("当前空间：", ""),
                provider=self.connection_label.text().replace("连接：", ""),
            )
            task["request"] = sanitize_text(text)
            task["plan_seq"] = int(binding["plan_seq"])
            self.tasks.insert(0, task)
            self._current_id = task["id"]
            self._refresh_task_list(select=True)
        task = self._current()
        if task is not None and not task.get("request"):
            task["request"] = sanitize_text(text)
            task["title"] = sanitize_text(text, 24) or "新任务"
        self._persist()

    def _current(self) -> dict | None:
        for task in self.tasks:
            if task.get("id") == self._current_id:
                return task
        return None

    def _reload_tasks(self) -> None:
        self._refresh_task_list(select=False)
        if self.tasks:
            self.task_list.setCurrentRow(0)

    def _refresh_task_list(self, select: bool) -> None:
        self.task_list.blockSignals(True)
        self.task_list.clear()
        for task in self.tasks:
            label = f"{task.get('title') or '新任务'}  ·  {_STATE_LABELS.get(task.get('state') or '', task.get('state') or '')}"
            item = QListWidgetItem(label)
            item.setData(Qt.ItemDataRole.UserRole, task.get("id"))
            self.task_list.addItem(item)
            if select and task.get("id") == self._current_id:
                self.task_list.setCurrentItem(item)
        self.task_list.blockSignals(False)

    def _on_task_changed(self, current, _previous) -> None:
        if current is None:
            return
        task_id = current.data(Qt.ItemDataRole.UserRole)
        if task_id == self._current_id and self.transcript.toPlainText():
            return
        if self._waiting:
            self.cancel_cloud()
        self._clear_draft()
        self.scope_label.clear()
        self._current_id = task_id or ""
        task = self._current()
        saved = self._memory.get(self._current_id)
        if saved:
            self.transcript.setHtml(saved)
        else:
            summary = (task or {}).get("summary") or "这条任务还没有留下结果。"
            valid = self._task_valid(task)
            note = "仍对应当前空间。" if valid else "空间或预览已变，只供查看。"
            self.transcript.setPlainText(summary + "\n" + note + "\n查看旧任务不会重新发送。")
        self._snapshot = None
        self.btn_confirm.setEnabled(False)
        self.btn_adopt.setEnabled(False)
        self.status.setText("正在查看已有任务，没有重新发送。")
        self._render_pipeline()

    def _task_valid(self, task: dict | None) -> bool:
        if not task:
            return False
        binding = self._binding_now()
        return task.get("space_id") == binding.get("space_id") and int(task.get("plan_seq") or 0) == int(binding.get("plan_seq") or 0)

    def _mark(self, action: str, status: str, basis: str, elapsed_ms: int) -> None:
        task = self._current()
        if task is None:
            return
        task.setdefault("steps", []).append({
            "action": action,
            "status": status,
            "elapsed_ms": int(elapsed_ms),
            "basis": basis,
        })
        task["updated"] = time.strftime("%Y-%m-%dT%H:%M:%S")
        task["draft_version"] = self._draft_version
        task["valid"] = self._task_valid(task)
        self._render_pipeline()
        self._render_details()
        self._persist()

    def _summary(self, text: str) -> None:
        task = self._current()
        if task is None:
            return
        task["summary"] = sanitize_text(text, 180)
        self._persist()

    def _set_state(self, state: str) -> None:
        task = self._current()
        if task is None:
            return
        task["state"] = state
        self._refresh_task_list(select=True)
        self._persist()

    def _render_pipeline(self) -> None:
        task = self._current()
        done = {step.get("action") for step in (task or {}).get("steps") or []}
        parts = []
        for name in _PIPELINE:
            parts.append(("✓ " if name in done else "○ ") + name)
        self.pipeline.setText("   ".join(parts))

    def _render_details(self) -> None:
        task = self._current()
        lines = []
        for step in (task or {}).get("steps") or []:
            lines.append(
                f"{step.get('action')}  {step.get('status')}  {step.get('elapsed_ms')}ms  {step.get('basis')}"
            )
        self.details.setPlainText("\n".join(lines))

    def _append(self, role: str, text: str) -> None:
        self.transcript.append(f"<p><b>{role}</b><br>{_escape(text)}</p>")
        if self._current_id:
            self._memory[self._current_id] = self.transcript.toHtml()

    def _persist(self) -> None:
        try:
            self.store.save(self.tasks, self.templates)
        except OSError:
            self.status.setText("任务记录这次没能写入本机应用数据目录。当前窗口里的内容还在。")
            return
        self._refresh_usage()


def _escape(text: str) -> str:
    return (
        (text or "")
        .replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
        .replace("\n", "<br>")
    )
