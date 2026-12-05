"""全局 AI 助手。进度和帮助立刻用本地记录；云端请求在后台，慢回包不挡住主窗口。"""

from __future__ import annotations

import json
import threading

from PySide6.QtCore import Qt, QThread, QUrl, Signal
from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QDialog, QHBoxLayout, QLabel, QLineEdit, QPushButton,
    QTextBrowser, QVBoxLayout, QWidget,
)

from ai_fallback import AiStop, chat_completion, is_local_ollama
from assistant_core import (
    ALLOWED_DIRECTIONS, AssistantReply, TurnGate, classify_intent, connection_id,
    connection_label, describe_snapshot, handle_turn, make_send_snapshot,
    parse_suggestions, snapshot_payload,
)
from local_model import JOB_HTTP_TIMEOUT_S


class _CloudWorker(QThread):
    done = Signal(int, str)
    failed = Signal(int, str)

    def __init__(self, settings, payload, token, parent=None):
        super().__init__(parent)
        self.settings = settings
        self.payload = payload
        self.token = token
        self.cancel_event = threading.Event()

    def request_cancel(self):
        self.cancel_event.set()

    def run(self):
        if self.cancel_event.is_set():
            self.failed.emit(self.token, "已取消这次提问")
            return
        try:
            # 本机模型第一次载入显卡时，整段生成结束前可能几十秒没有字节。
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


class _SuggestionRow(QWidget):
    def __init__(self, suggestion: dict, current_target: str, parent=None):
        super().__init__(parent)
        self.file_id = suggestion["file_id"]
        self.reason = suggestion.get("reason") or ""
        self.kept = True
        self.direction = QComboBox()
        self.direction.addItems(list(ALLOWED_DIRECTIONS))
        current = suggestion.get("direction") or "待定"
        if current in ALLOWED_DIRECTIONS:
            self.direction.setCurrentText(current)
        self.semester = QLineEdit(suggestion.get("semester") or "")
        self.semester.setPlaceholderText("学期")
        self.category = QLineEdit(suggestion.get("category") or "")
        self.category.setPlaceholderText("类别")
        self.inner_path = QLineEdit(suggestion.get("inner_path") or "")
        self.inner_path.setPlaceholderText("内部路径")
        reject = QPushButton("不采用")
        reject.clicked.connect(self.reject_row)
        head = QLabel(
            f"{self.file_id}\n当前：{current_target or '保持原位'}"
            f"\n建议：{suggestion.get('direction') or '待定'}"
        )
        head.setWordWrap(True)
        row = QHBoxLayout(self)
        row.addWidget(head, 1)
        row.addWidget(self.direction)
        row.addWidget(self.semester)
        row.addWidget(self.category)
        row.addWidget(self.inner_path)
        row.addWidget(reject)

    def reject_row(self) -> None:
        self.kept = False
        self.setEnabled(False)

    def value(self) -> dict | None:
        if not self.kept:
            return None
        return {
            "file_id": self.file_id,
            "direction": self.direction.currentText(),
            "semester": self.semester.text().strip(),
            "category": self.category.text().strip(),
            "inner_path": self.inner_path.text().strip(),
            "reason": self.reason,
        }


class AssistantDialog(QDialog):
    def __init__(self, host):
        super().__init__(host)
        self.host = host
        self.setWindowTitle("AI 助手")
        self.setModal(False)
        self.resize(520, 720)
        self.gate = TurnGate()
        self._worker: _CloudWorker | None = None
        self._pending: AssistantReply | None = None
        self._grant = None
        self._binding: dict | None = None
        self._confirmed_ids: set[str] = set()
        self.card = QLabel("任务状态会显示在这里。")
        self.card.setWordWrap(True)
        self.card.setStyleSheet(
            "background:#F8FAFC;border:1px solid #E2E8F0;border-radius:8px;padding:8px;")
        self.transcript = QTextBrowser()
        self.transcript.setOpenLinks(False)
        self.transcript.anchorClicked.connect(self._open_link)
        self.input = QLineEdit()
        self.input.setPlaceholderText("问问进度、怎么操作，或选中文件后再问归类")
        self.input.returnPressed.connect(self.send)
        self.diagnostic = QCheckBox("把脱敏诊断一并发送")
        self.diagnostic.setChecked(False)
        self.status = QLabel("")
        self.status.setWordWrap(True)
        send = QPushButton("发送")
        send.clicked.connect(self.send)
        self.btn_confirm = QPushButton("确认发送")
        self.btn_confirm.setEnabled(False)
        self.btn_confirm.clicked.connect(self.confirm_send)
        self.btn_cancel = QPushButton("取消这次提问")
        self.btn_cancel.setEnabled(False)
        self.btn_cancel.clicked.connect(self.cancel_cloud)
        task_btn = QPushButton("查看任务状态")
        task_btn.clicked.connect(self.host.on_show_task_status)
        self.btn_action = QPushButton("打开对应步骤")
        self.btn_action.setEnabled(False)
        self.btn_action.clicked.connect(self._run_action)
        self._action = ""
        self.suggestion_host = QWidget()
        self.suggestion_lay = QVBoxLayout(self.suggestion_host)
        self.suggestion_lay.setContentsMargins(0, 0, 0, 0)
        self._rows: list[_SuggestionRow] = []
        self.btn_adopt = QPushButton("采纳到本次预览")
        self.btn_adopt.setEnabled(False)
        self.btn_adopt.clicked.connect(self._adopt)
        row = QHBoxLayout()
        row.addWidget(send)
        row.addWidget(self.btn_confirm)
        row.addWidget(self.btn_cancel)
        row.addWidget(task_btn)
        lay = QVBoxLayout(self)
        lay.addWidget(QLabel("任务状态"))
        lay.addWidget(self.card)
        lay.addWidget(self.transcript, 1)
        lay.addWidget(self.suggestion_host)
        lay.addWidget(self.diagnostic)
        lay.addWidget(self.input)
        lay.addLayout(row)
        lay.addWidget(self.btn_action)
        lay.addWidget(self.btn_adopt)
        lay.addWidget(self.status)
        self.refresh_status()

    def running_workers(self):
        worker = self._worker
        if worker is not None and worker.isRunning():
            return [worker]
        return []

    def closeEvent(self, event):
        self._stop_waiting(detach=True)
        super().closeEvent(event)

    def refresh_status(self) -> None:
        import time
        from task_status import render_status
        view = self.host.task.ledger.view()
        head, detail = render_status(view, time.monotonic())
        self.card.setText(head + ("\n" + detail if detail else ""))
        self._sync_adopt_button()

    def send(self) -> None:
        text = self.input.text().strip()
        if not text:
            return
        self.input.clear()
        self.refresh_status()
        self._append("我", text)
        if classify_intent(text) == "classify":
            self._present_grant(text)
            return
        head, detail = self.card.text().split("\n", 1) if "\n" in self.card.text() else (self.card.text(), "")
        store = None
        if classify_intent(text) == "search":
            store = self.host.assistant_index_store()
        try:
            reply = handle_turn(
                text,
                status_text=head,
                status_detail=detail,
                space_id=self.host.assistant_space_id(),
                files=[],
                confirmed=False,
                include_diagnostic=False,
                diagnostic="",
                store=store,
                names=self.host.assistant_scan_names(),
            )
        finally:
            if store is not None:
                store.close()
        if not reply.cloud:
            self._show_local(reply)
            return
        settings = self._settings()
        if settings is None or not settings.ready():
            self._append("助手", "还没有可用的 AI 连接。进度和操作说明仍然可以问。")
            self.status.setText("还没有可用的 AI 连接。")
            return
        self._start_cloud(reply)

    def confirm_send(self) -> None:
        grant = self._grant
        if grant is None:
            self.status.setText("还没有待确认的清单。")
            return
        if self._worker is not None and self._worker.isRunning():
            self.status.setText("已有一个请求在进行。")
            return
        live = self._capture(grant.question)
        if live != grant:
            self._grant = live
            self._append("助手", "选择、问题、计划或连接已经变化，需要重新确认。\n" + self._describe(live))
            self.btn_confirm.setEnabled(self._can_confirm(live))
            self.status.setText("清单已按当前选择重列。点「确认发送」才会发出新的这一份。")
            return
        if not live.files:
            self.btn_confirm.setEnabled(False)
            self.status.setText("还没有选中文件。确认发送保持关闭。")
            return
        settings = self._settings()
        if settings is None or not settings.ready():
            self.btn_confirm.setEnabled(False)
            self.status.setText("还没有可用的模型连接。确认发送保持关闭。")
            return
        self._grant = None
        self.btn_confirm.setEnabled(False)
        reply = AssistantReply(
            "classify",
            "已确认范围，正在请求已配置的模型。",
            cloud=True,
            payload=snapshot_payload(live),
        )
        self._confirmed_ids = {item[0] for item in live.files if item[0]}
        self._start_cloud(reply)

    def cancel_cloud(self) -> None:
        self._stop_waiting(detach=False)
        self.status.setText("已经停止等待。服务如果仍在处理，结果也不会再显示或采纳。")

    def _present_grant(self, question: str) -> None:
        snapshot = self._capture(question)
        self._grant = snapshot
        self._clear_suggestions()
        self._append("助手", self._describe(snapshot))
        self.btn_confirm.setEnabled(self._can_confirm(snapshot))
        if not snapshot.files:
            self.status.setText("还没有选中文件。确认发送保持关闭。")
        elif not self._can_confirm(snapshot):
            self.status.setText("清单已列出。还没有可用的模型连接，确认发送保持关闭。")
        else:
            self.status.setText("清单已锁定。点「确认发送」才会发出这一份。再输入问题不会代替确认。")

    def _capture(self, question: str):
        include = self.diagnostic.isChecked()
        diagnostic = ""
        if include and hasattr(self.host, "task_diagnostic"):
            diagnostic = self.host.task_diagnostic()
        files = self.host.assistant_files() if hasattr(self.host, "assistant_files") else []
        return make_send_snapshot(
            space_id=self.host.assistant_space_id(),
            plan_token=self.host.assistant_plan_token() if hasattr(self.host, "assistant_plan_token") else "",
            question=question,
            settings=self._settings(),
            include_diagnostic=include,
            diagnostic=diagnostic,
            files=files,
        )

    def _describe(self, snapshot) -> str:
        return describe_snapshot(snapshot, label=connection_label(self._settings()))

    def _can_confirm(self, snapshot) -> bool:
        settings = self._settings()
        return bool(snapshot.files) and settings is not None and settings.ready()

    def _settings(self):
        if hasattr(self.host, "assistant_settings"):
            return self.host.assistant_settings()
        return None

    def _context(self) -> tuple:
        return (
            self.host.assistant_space_id(),
            self.host.assistant_config_version(),
            self.host.assistant_plan_token() if hasattr(self.host, "assistant_plan_token") else "",
            connection_id(self._settings()),
        )

    def _start_cloud(self, reply: AssistantReply) -> None:
        settings = self._settings()
        space_id, config_version, plan_token, conn = self._context()
        token = self.gate.begin(space_id, config_version, plan_token, conn)
        self._pending = reply
        self._binding = self.gate.binding()
        self.status.setText("正在等待模型。本地任务状态仍然可以查看。")
        self.btn_cancel.setEnabled(True)
        worker = _CloudWorker(settings, reply.payload, token, None)
        self._worker = worker
        worker.done.connect(self._on_cloud)
        worker.failed.connect(self._on_cloud_failed)
        worker.start()

    def _stop_waiting(self, *, detach: bool) -> None:
        self._grant = None
        self.btn_confirm.setEnabled(False)
        self._clear_suggestions()
        self.gate.begin(*self._context())
        self.btn_cancel.setEnabled(False)
        worker = self._worker
        self._worker = None
        if worker is None:
            return
        worker.request_cancel()
        for signal, slot in ((worker.done, self._on_cloud), (worker.failed, self._on_cloud_failed)):
            try:
                signal.disconnect(slot)
            except (RuntimeError, TypeError):
                pass
        if detach and hasattr(self.host, "retain_assistant_worker"):
            self.host.retain_assistant_worker(worker)
        elif worker.isRunning() and hasattr(self.host, "retain_assistant_worker"):
            self.host.retain_assistant_worker(worker)

    def _on_cloud(self, token: int, text: str) -> None:
        self.btn_cancel.setEnabled(False)
        if not self.gate.accept(token, *self._context()):
            self.status.setText("这条回复已经过期，没有采用。")
            self._append("助手", "这条回复已经过期，没有采用。")
            return
        self.status.setText("模型已经返回。")
        pending = self._pending
        if pending is not None and pending.intent == "classify":
            try:
                suggestions = parse_suggestions(text, set(self._confirmed_ids))
            except ValueError as exc:
                self._append("助手", f"建议没有采用：{exc}")
                self._clear_suggestions()
                self.status.setText("这次请求失败。建议没有采用。")
                return
            self._show_suggestions(suggestions)
            return
        self._append("AI 建议", text)

    def _on_cloud_failed(self, token: int, message: str) -> None:
        self.btn_cancel.setEnabled(False)
        if not self.gate.accept(token, *self._context()):
            self.status.setText("这条回复已经过期，没有采用。")
            return
        self.status.setText("这次请求失败。")
        self._append("助手", message or "请求失败")

    def _show_local(self, reply: AssistantReply) -> None:
        if reply.intent == "search" and reply.hits:
            lines = [reply.text.split("\n", 1)[0]]
            body = "<p><b>助手</b><br>" + _escape(lines[0])
            for hit in reply.hits:
                rel = str(hit.get("rel_path") or "")
                body += f"<br>· <a href=\"hit:{_escape(rel)}\">{_escape(rel)}</a>"
            body += "</p>"
            self.transcript.append(body)
        else:
            self._append("助手", reply.text)
        self._action = reply.action
        self.btn_action.setEnabled(bool(reply.action))
        if reply.intent != "classify":
            self._clear_suggestions()
        self.status.setText("这是本机结果。")

    def _show_suggestions(self, suggestions: list[dict]) -> None:
        self._clear_suggestion_rows()
        targets = {}
        if hasattr(self.host, "assistant_files"):
            for item in self.host.assistant_files():
                targets[item.get("file_id") or ""] = item.get("target") or ""
        lines = ["下面是去向差异。可以改方向后再采纳，不采用的项不会写入。采纳只改本次预览。"]
        for item in suggestions:
            current = targets.get(item["file_id"], "")
            lines.append(
                f"· {item['file_id']}：{current or '保持原位'} → {item['direction']}"
                f"{(' / ' + item['category']) if item['category'] else ''}"
            )
            row = _SuggestionRow(item, current, self.suggestion_host)
            self._rows.append(row)
            self.suggestion_lay.addWidget(row)
        self._append("AI 建议", "\n".join(lines))
        self._sync_adopt_button()

    def _clear_suggestions(self) -> None:
        self._binding = None
        self._confirmed_ids = set()
        self._clear_suggestion_rows()
        self.btn_adopt.setEnabled(False)

    def _clear_suggestion_rows(self) -> None:
        for row in self._rows:
            row.setParent(None)
            row.deleteLater()
        self._rows = []

    def _sync_adopt_button(self) -> None:
        if not self._rows or self._binding is None:
            self.btn_adopt.setEnabled(False)
            return
        self.btn_adopt.setEnabled(self._binding_current())

    def _binding_current(self) -> bool:
        binding = self._binding or {}
        space_id, config_version, plan_token, conn = self._context()
        return (
            binding.get("space_id") == space_id
            and int(binding.get("config_version", -1)) == int(config_version)
            and binding.get("plan_token") == plan_token
            and binding.get("connection_id") == conn
        )

    def _append(self, role: str, text: str) -> None:
        self.transcript.append(f"<p><b>{role}</b><br>{_escape(text)}</p>")

    def _open_link(self, url: QUrl) -> None:
        target = url.toString()
        if target.startswith("hit:"):
            rel = target[4:]
            note = "当前预览里没有这个文件。"
            if hasattr(self.host, "assistant_reveal"):
                note = self.host.assistant_reveal(rel)
            self.status.setText(note)

    def _run_action(self) -> None:
        if self._action and hasattr(self.host, "assistant_navigate"):
            self.host.assistant_navigate(self._action)

    def _adopt(self) -> None:
        if not self._binding_current():
            self.btn_adopt.setEnabled(False)
            self.status.setText("空间、预览或模型连接已经变化，旧建议不能写入。")
            self._append("助手", "空间、预览或模型连接已经变化，旧建议不能写入。")
            return
        suggestions = [item for item in (row.value() for row in self._rows) if item]
        if not suggestions:
            self.status.setText("没有要写入的建议。")
            return
        if hasattr(self.host, "assistant_adopt"):
            note = self.host.assistant_adopt(suggestions, dict(self._binding), set(self._confirmed_ids))
            self._append("助手", note)
            self.status.setText(note)


def _escape(text: str) -> str:
    return (
        (text or "")
        .replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace("\n", "<br>")
    )
