"""设置里的本地模型入口。检测不下载；确认后才调用官方 pull。"""

from __future__ import annotations

import threading

from PySide6.QtCore import Qt, QThread, Signal
from PySide6.QtGui import QDesktopServices
from PySide6.QtCore import QUrl
from PySide6.QtWidgets import (
    QDialog, QHBoxLayout, QLabel, QPushButton, QVBoxLayout,
)

from ai_fallback import AiSettings, save_settings
from local_model import (
    JOB_HTTP_TIMEOUT_S, LOOPBACK_CHAT, PROBE_HTTP_TIMEOUT_S, ProbeCache,
    HttpTransport, install_url, next_action, probe_machine, probe_ollama,
    pull_model, recommend, trial_model,
)


class _Job(QThread):
    done = Signal(object)
    failed = Signal(str)

    def __init__(self, fn, parent=None):
        super().__init__(parent)
        self._fn = fn
        self.cancel_event = threading.Event()

    def run(self):
        try:
            self.done.emit(self._fn(self.cancel_event))
        except Exception as exc:  # noqa: BLE001
            self.failed.emit(str(exc))


class LocalModelDialog(QDialog):
    def __init__(self, settings: AiSettings, parent=None, transport=None, probe=None):
        super().__init__(parent)
        self.setWindowTitle("本地模型")
        self.setModal(False)
        self.resize(520, 460)
        self._settings = settings
        self._transport = transport or HttpTransport(
            timeout=PROBE_HTTP_TIMEOUT_S,
            long_timeout=JOB_HTTP_TIMEOUT_S,
        )
        self._probe_override = probe
        self._cache = ProbeCache()
        self._rec = None
        self._ollama = None
        self._machine = None
        self._job: _Job | None = None
        self._downloaded = False
        self.card = QLabel("点「检测这台电脑」后，才会读取本机配置。")
        self.card.setWordWrap(True)
        self.status = QLabel("")
        self.status.setWordWrap(True)
        self.btn_detect = QPushButton("检测这台电脑")
        self.btn_detect.clicked.connect(self.detect)
        self.btn_lighter = QPushButton("改用更轻的模型")
        self.btn_lighter.clicked.connect(lambda: self.detect(prefer="qwen3:1.7b"))
        self.btn_install = QPushButton("安装运行环境")
        self.btn_install.clicked.connect(self.open_install)
        self.btn_confirm = QPushButton("确认下载并试跑")
        self.btn_confirm.clicked.connect(self.confirm_download)
        self.btn_trial = QPushButton("试跑已有模型")
        self.btn_trial.clicked.connect(self.trial_only)
        self.btn_use = QPushButton("使用本地模型")
        self.btn_use.clicked.connect(self.use_local)
        self.btn_use.setEnabled(False)
        for button in (self.btn_lighter, self.btn_install, self.btn_confirm, self.btn_trial):
            button.setEnabled(False)
        row = QHBoxLayout()
        for button in (
            self.btn_detect, self.btn_lighter, self.btn_install,
            self.btn_confirm, self.btn_trial,
        ):
            row.addWidget(button)
        lay = QVBoxLayout(self)
        lay.addWidget(self.card)
        lay.addLayout(row)
        lay.addWidget(self.btn_use)
        lay.addWidget(self.status)
        lay.addStretch(1)
        note = QLabel(
            "下载由本机 Ollama 执行。暂停和断点续传还没有在目标版本上实测，"
            "这里只提供退出本次等待。已有模型目录不会被改写。"
        )
        note.setWordWrap(True)
        lay.addWidget(note)

    def detect(self, prefer: str = "") -> None:
        if self._probe_override is not None:
            machine, ollama = self._probe_override
        else:
            def load():
                return probe_machine(), probe_ollama(self._transport)
            machine, ollama = self._cache.get(load)
            machine = probe_machine()
        self._machine = machine
        self._ollama = ollama
        self._rec = recommend(machine, ollama, prefer=prefer or "")
        self._render()

    def _render(self) -> None:
        machine = self._machine
        ollama = self._ollama
        rec = self._rec
        if machine is None or ollama is None or rec is None:
            return
        ram = _mb(machine.ram_bytes)
        disk = _mb(machine.disk_free_bytes)
        lines = [
            f"系统 {machine.system} {machine.arch}",
            f"内存 {ram}",
            f"显存 {machine.vram_note}",
            f"磁盘剩余 {disk}",
        ]
        if ollama.reachable:
            lines.append(f"Ollama {ollama.version or '版本未知'}，已有 {len(ollama.models)} 个模型")
        else:
            lines.append("还没有检测到可用的 Ollama。")
        if rec.candidate is not None:
            lines.append(f"推荐 {rec.candidate.label}（{rec.candidate.tag}）")
            lines.append(f"参考体积约 {_mb(rec.candidate.reference_bytes)}，以实际下载事件为准")
            lines.append(rec.reason)
        action = next_action(ollama, rec)
        self.btn_install.setEnabled(action == "install")
        self.btn_confirm.setEnabled(action == "confirm_download")
        self.btn_trial.setEnabled(action == "trial")
        self.btn_lighter.setEnabled(rec.candidate is not None and rec.candidate.tag != "qwen3:1.7b")
        self.card.setText("\n".join(lines))
        if action == "blocked":
            self.status.setText(rec.blocked or rec.reason)
        elif action == "install":
            self.status.setText("先安装官方运行环境，回到这里会自动再检测，不用重选模型。")
        elif action == "trial":
            self.status.setText("将复用已安装的模型。确认试跑后才会向本机服务发一条示例文本。")
        else:
            self.status.setText("还没有开始下载。点「确认下载并试跑」后才会请求官方下载接口。")

    def open_install(self) -> None:
        system = self._machine.system if self._machine else ""
        QDesktopServices.openUrl(QUrl(install_url(system)))
        self.status.setText("已打开官方安装说明。安装完成后点「检测这台电脑」。")

    def confirm_download(self) -> None:
        rec = self._rec
        if rec is None or rec.candidate is None or rec.blocked or rec.reuse:
            return
        fresh = probe_machine()
        self._machine = fresh
        again = recommend(fresh, self._ollama, prefer=rec.candidate.tag)
        if again.blocked:
            self._rec = again
            self._render()
            return
        self._start_job(lambda _cancel: self._download_and_trial(rec.candidate.tag))

    def trial_only(self) -> None:
        rec = self._rec
        if rec is None or rec.candidate is None:
            return
        if self._host_busy():
            self.status.setText("大目录任务还在进行，试跑先等它结束。")
            return
        tag = rec.candidate.tag
        self._start_job(lambda _cancel: self._trial(tag))

    def _download_and_trial(self, tag: str):
        state = pull_model(tag, self._transport, confirmed=True)
        if not state.success:
            return {"kind": "pull", "ok": False, "state": state, "text": state.error or "下载没有完成"}
        if self._host_busy():
            return {"kind": "pull", "ok": True, "state": state, "text": "已下载。大目录任务还在进行，试跑先等它结束。"}
        ok, text = trial_model(tag, self._transport)
        return {"kind": "trial", "ok": ok, "state": state, "text": text, "tag": tag}

    def _trial(self, tag: str):
        ok, text = trial_model(tag, self._transport)
        return {"kind": "trial", "ok": ok, "text": text, "tag": tag}

    def _start_job(self, fn) -> None:
        if self._job is not None and self._job.isRunning():
            self.status.setText("已有一个本地模型任务在进行。")
            return
        self.btn_confirm.setEnabled(False)
        self.btn_trial.setEnabled(False)
        job = _Job(fn, self)
        self._job = job
        job.done.connect(self._on_job)
        job.failed.connect(self._on_job_failed)
        job.start()
        self.status.setText("正在进行。退出这个窗口只结束本次等待，共享下载由 Ollama 自己负责。")

    def _on_job(self, result: dict) -> None:
        # 刷新会按当前步骤重写状态行，所以最终结果必须写在刷新之后。
        self._render()
        text = result.get("text") or ""
        if result.get("ok"):
            self._downloaded = True
            self.btn_use.setEnabled(True)
            self.status.setText("本地 AI 已就绪。" if result.get("kind") == "trial" else text)
        else:
            self.status.setText(text or "已下载，试跑失败")
            if result.get("kind") == "pull" and result.get("state") is not None and result["state"].success:
                self._downloaded = True
                self.status.setText("已下载，试跑失败")

    def _on_job_failed(self, message: str) -> None:
        self._render()
        self.status.setText(message)

    def _host_busy(self) -> bool:
        host = self.parent()
        task = getattr(host, "task", None)
        if task is None:
            return False
        return bool(getattr(task, "busy", False)) and getattr(task, "kind", "") in {
            "scan", "plan", "execute",
        }

    def use_local(self) -> None:
        rec = self._rec
        if rec is None or rec.candidate is None or not self.btn_use.isEnabled():
            return
        # 显式新建免凭据本机配置：不沿用原对象，旧云端密钥不会写进本机配置。
        settings = AiSettings(
            provider_id="ollama",
            base_url=LOOPBACK_CHAT,
            model=rec.candidate.tag,
            api_key="",
            enabled=True,
            setup_dismissed=bool(getattr(self._settings, "setup_dismissed", False)),
        )
        try:
            save_settings(settings)
        except OSError as exc:
            self.status.setText(f"本地配置没有写入：{exc}")
            return
        host = self.parent()
        if host is not None and hasattr(host, "_ai_settings"):
            host._ai_settings = settings
            if hasattr(host, "_refresh_ai_presence"):
                host._refresh_ai_presence()
        self.status.setText("已改用本机回环上的这个模型。云端要在 AI 配置里再改。")

    def showEvent(self, event):
        super().showEvent(event)
        if self._machine is None:
            return
        self.detect(prefer=self._rec.candidate.tag if self._rec and self._rec.candidate else "")


def _mb(value) -> str:
    if value is None:
        return "未知"
    return f"{value / (1024 * 1024):.0f} MB"
