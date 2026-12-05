"""全局 AI 助手。进度和帮助立刻用本地记录；云端请求在后台，慢回包不挡住主窗口。"""

from __future__ import annotations

import json
import threading

from PySide6.QtCore import Qt, QThread, Signal
from PySide6.QtWidgets import (
    QCheckBox, QDialog, QHBoxLayout, QLabel, QLineEdit, QPushButton,
    QTextBrowser, QVBoxLayout,
)

from ai_fallback import AiStop, chat_completion, is_local_ollama
from assistant_core import (
    AssistantReply, TurnGate, classify_intent, handle_turn, parse_suggestions,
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


class AssistantDialog(QDialog):
    def __init__(self, host):
        super().__init__(host)
        self.host = host
        self.setWindowTitle("AI 助手")
        self.setModal(False)
        self.resize(460, 640)
        self.gate = TurnGate()
        self._worker: _CloudWorker | None = None
        self._pending: AssistantReply | None = None
        self.card = QLabel("任务状态会显示在这里。")
        self.card.setWordWrap(True)
        self.card.setStyleSheet(
            "background:#F8FAFC;border:1px solid #E2E8F0;border-radius:8px;padding:8px;")
        self.transcript = QTextBrowser()
        self.transcript.setOpenLinks(False)
        self.input = QLineEdit()
        self.input.setPlaceholderText("问问进度、怎么操作，或选中文件后再问归类")
        self.input.returnPressed.connect(self.send)
        self.diagnostic = QCheckBox("把脱敏诊断一并发送")
        self.diagnostic.setChecked(False)
        self.status = QLabel("")
        self.status.setWordWrap(True)
        send = QPushButton("发送")
        send.clicked.connect(self.send)
        self.btn_cancel = QPushButton("取消这次提问")
        self.btn_cancel.setEnabled(False)
        self.btn_cancel.clicked.connect(self.cancel_cloud)
        task_btn = QPushButton("查看任务状态")
        task_btn.clicked.connect(self.host.on_show_task_status)
        self.btn_action = QPushButton("打开对应步骤")
        self.btn_action.setEnabled(False)
        self.btn_action.clicked.connect(self._run_action)
        self._action = ""
        self.btn_adopt = QPushButton("采纳到本次预览")
        self.btn_adopt.setEnabled(False)
        self.btn_adopt.clicked.connect(self._adopt)
        self._suggestions: list[dict] = []
        row = QHBoxLayout()
        row.addWidget(send)
        row.addWidget(self.btn_cancel)
        row.addWidget(task_btn)
        lay = QVBoxLayout(self)
        lay.addWidget(QLabel("任务状态"))
        lay.addWidget(self.card)
        lay.addWidget(self.transcript, 1)
        lay.addWidget(self.diagnostic)
        lay.addWidget(self.input)
        lay.addLayout(row)
        lay.addWidget(self.btn_action)
        lay.addWidget(self.btn_adopt)
        lay.addWidget(self.status)
        self.refresh_status()

    def closeEvent(self, event):
        worker = self._worker
        if worker is not None and worker.isRunning():
            worker.cancel_event.set()
            worker.setParent(None)
            worker.finished.connect(worker.deleteLater)
            self._worker = None
        super().closeEvent(event)

    def refresh_status(self) -> None:
        import time
        from task_status import render_status
        view = self.host.task.ledger.view()
        head, detail = render_status(view, time.monotonic())
        self.card.setText(head + ("\n" + detail if detail else ""))

    def send(self) -> None:
        text = self.input.text().strip()
        if not text:
            return
        self.input.clear()
        self.refresh_status()
        self._append("我", text)
        head, detail = self.card.text().split("\n", 1) if "\n" in self.card.text() else (self.card.text(), "")
        files = self.host.assistant_files() if hasattr(self.host, "assistant_files") else []
        confirmed = bool(getattr(self, "_confirm_files", False)) and bool(files)
        # 分类问题先展示范围；下一次发送同一批文件才算确认。
        if "归哪" in text or "建议归" in text or "分到哪" in text or "待定文件" in text:
            if not getattr(self, "_armed_classify", False):
                confirmed = False
                self._armed_classify = True
            else:
                confirmed = bool(files)
                self._armed_classify = False
        else:
            self._armed_classify = False
            confirmed = False
        store = None
        if classify_intent(text) == "search":
            store = self.host.assistant_index_store()
        try:
            reply = handle_turn(
                text,
                status_text=head,
                status_detail=detail,
                space_id=self.host.assistant_space_id(),
                files=files,
                confirmed=confirmed,
                include_diagnostic=self.diagnostic.isChecked(),
                diagnostic=self.host.task_diagnostic() if self.diagnostic.isChecked() else "",
                store=store,
                names=self.host.assistant_scan_names(),
            )
        finally:
            if store is not None:
                store.close()
        if not reply.cloud:
            self._show_local(reply)
            return
        settings = self.host.assistant_settings()
        if settings is None or not settings.ready():
            self._append("助手", "还没有可用的 AI 连接。进度和操作说明仍然可以问。")
            return
        token = self.gate.begin(
            self.host.assistant_space_id(), self.host.assistant_config_version())
        self._pending = reply
        self._pending_files = list(files)
        self.status.setText("正在等待模型。本地任务状态仍然可以查看。")
        self.btn_cancel.setEnabled(True)
        worker = _CloudWorker(settings, reply.payload, token, self)
        self._worker = worker
        worker.done.connect(self._on_cloud)
        worker.failed.connect(self._on_cloud_failed)
        worker.start()

    def cancel_cloud(self) -> None:
        worker = self._worker
        if worker is not None:
            worker.cancel_event.set()
        self.gate.begin(self.host.assistant_space_id(), self.host.assistant_config_version())
        self.btn_cancel.setEnabled(False)
        self.status.setText("已取消这次提问。迟到的回复会被忽略。")

    def _on_cloud(self, token: int, text: str) -> None:
        self.btn_cancel.setEnabled(False)
        if not self.gate.accept(
                token, self.host.assistant_space_id(), self.host.assistant_config_version()):
            self._append("助手", "这条回复已经过期，没有采用。")
            return
        pending = self._pending
        if pending is not None and pending.intent == "classify":
            allowed = {item.get("file_id") or item.get("rel_path") for item in self._pending_files}
            try:
                suggestions = parse_suggestions(text, {item for item in allowed if item})
            except ValueError as exc:
                self._append("助手", f"建议没有采用：{exc}")
                self._suggestions = []
                self.btn_adopt.setEnabled(False)
                return
            self._suggestions = suggestions
            lines = ["可以编辑后再采纳。采纳只改本次预览，不写入长期偏好。"]
            for item in suggestions:
                lines.append(
                    f"· {item['file_id']} → {item['direction']}"
                    f"{' / ' + item['category'] if item['category'] else ''}"
                    f"（{item['reason'] or '无额外依据'}）"
                )
            self._append("AI 建议", "\n".join(lines))
            self.btn_adopt.setEnabled(bool(suggestions))
            return
        self._append("AI 建议", text)

    def _on_cloud_failed(self, token: int, message: str) -> None:
        self.btn_cancel.setEnabled(False)
        if not self.gate.accept(
                token, self.host.assistant_space_id(), self.host.assistant_config_version()):
            self.status.setText("过期的失败回复已忽略。")
            return
        self._append("助手", message or "请求失败")

    def _show_local(self, reply: AssistantReply) -> None:
        self._append("助手", reply.text)
        self._action = reply.action
        self.btn_action.setEnabled(bool(reply.action))
        self._suggestions = []
        self.btn_adopt.setEnabled(False)
        if reply.intent == "classify":
            self.status.setText("还没有把文件发给模型。再发送一次即确认当前选中范围。")

    def _append(self, role: str, text: str) -> None:
        self.transcript.append(f"<p><b>{role}</b><br>{_escape(text)}</p>")

    def _run_action(self) -> None:
        if self._action and hasattr(self.host, "assistant_navigate"):
            self.host.assistant_navigate(self._action)

    def _adopt(self) -> None:
        if not self._suggestions:
            return
        if hasattr(self.host, "assistant_adopt"):
            note = self.host.assistant_adopt(self._suggestions)
            self._append("助手", note)


def _escape(text: str) -> str:
    return (text or "").replace("&", "&amp;").replace("<", "&lt;").replace("\n", "<br>")
