"""设置里的本地模型入口。检测不下载；确认后才调用官方 pull。"""

from __future__ import annotations

import threading

from PySide6.QtCore import Qt, QThread, Signal
from PySide6.QtGui import QDesktopServices
from PySide6.QtCore import QUrl
from PySide6.QtWidgets import (
    QDialog, QHBoxLayout, QLabel, QPushButton, QVBoxLayout,
)

from ai_fallback import AiSettings, apply_provider_defaults, save_settings
from local_model import (
    JOB_HTTP_TIMEOUT_S, LOOPBACK_CHAT, OLLAMA_ORIGIN, PROBE_HTTP_TIMEOUT_S,
    HttpTransport, format_pull, install_url, model_installed,
    next_action, probe_machine, probe_ollama, pull_model, recommend,
    trial_model,
)


class _Job(QThread):
    done = Signal(object)
    failed = Signal(str)
    progress = Signal(str)

    def __init__(self, fn, parent=None):
        super().__init__(parent)
        self._fn = fn
        self.cancel_event = threading.Event()

    def run(self):
        try:
            self.done.emit(self._fn(self.cancel_event, self.progress.emit))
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
        self._rec = None
        self._ollama = None
        self._machine = None
        self._job: _Job | None = None
        self._proof: tuple[str, str] | None = None
        self._owned_task = False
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
        if not isinstance(prefer, str):
            prefer = ""
        if self._job is not None and self._job.isRunning():
            self.status.setText("已有一个本地模型任务在进行。")
            return
        self.status.setText("正在探测本机。")
        self._start_job(lambda _cancel, _progress: self._run_detect(prefer), phase="探测本机")

    def _run_detect(self, prefer: str):
        if self._probe_override is not None:
            machine, ollama = self._probe_override
        else:
            machine = probe_machine()
            ollama = probe_ollama(self._transport)
        return {"kind": "detect", "machine": machine, "ollama": ollama, "prefer": prefer}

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
            f"总内存 {ram}",
            f"可用内存 {_mb(machine.ram_available_bytes)}",
            f"显存 {machine.vram_note}",
            f"模型目录 {machine.model_dir or '未知'}",
            f"磁盘剩余 {disk}（{machine.disk_path_note}）",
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
        self._sync_use_button()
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
        if self._host_busy():
            self.status.setText("大目录任务还在进行，下载和试跑先等它结束。")
            return
        tag = rec.candidate.tag
        self._start_job(
            lambda _cancel, progress: self._download_and_trial(tag, progress),
            phase="下载模型",
        )

    def trial_only(self) -> None:
        rec = self._rec
        if rec is None or rec.candidate is None:
            return
        if self._host_busy():
            self.status.setText("大目录任务还在进行，试跑先等它结束。")
            return
        tag = rec.candidate.tag
        self._start_job(lambda _cancel, _progress: self._trial(tag), phase="试跑本地模型")

    def _download_and_trial(self, tag: str, progress):
        fresh = probe_machine()
        again = recommend(fresh, self._ollama, prefer=tag)
        if again.blocked:
            return {
                "kind": "blocked", "ok": False, "machine": fresh, "rec": again,
                "text": again.blocked, "tag": tag,
            }
        if self._host_busy():
            return {"kind": "pull", "ok": False, "tag": tag, "text": "大目录任务还在进行，下载和试跑先等它结束。"}
        progress("下载模型")
        state = pull_model(
            tag, self._transport, confirmed=True,
            on_progress=lambda item: progress(format_pull(item)),
        )
        if not state.success:
            return {"kind": "pull", "ok": False, "state": state, "tag": tag, "text": state.error or "下载没有完成"}
        progress("正在核对已安装模型。")
        ollama = probe_ollama(self._transport)
        if not model_installed(ollama.models, tag):
            return {
                "kind": "pull", "ok": False, "state": state, "ollama": ollama, "tag": tag,
                "text": "已下载，但本机列表里还没有这个模型，没有试跑。",
            }
        if self._host_busy():
            return {
                "kind": "pull", "ok": False, "state": state, "ollama": ollama, "tag": tag,
                "text": "已下载。大目录任务还在进行，试跑先等它结束。",
            }
        progress("正在试跑。")
        ok, text = trial_model(tag, self._transport)
        return {"kind": "trial", "ok": ok, "state": state, "ollama": ollama, "text": text, "tag": tag}

    def _trial(self, tag: str):
        ok, text = trial_model(tag, self._transport)
        return {"kind": "trial", "ok": ok, "text": text, "tag": tag}

    def _start_job(self, fn, phase: str) -> None:
        if self._job is not None and self._job.isRunning():
            self.status.setText("已有一个本地模型任务在进行。")
            return
        self._job_phase = phase
        self.btn_confirm.setEnabled(False)
        self.btn_trial.setEnabled(False)
        self._arm_task(phase)
        job = _Job(fn, self)
        self._job = job
        job.progress.connect(self._on_progress)
        job.done.connect(self._on_job)
        job.failed.connect(self._on_job_failed)
        job.start()

    def _on_progress(self, text: str) -> None:
        self.status.setText(text)
        if not self._owned_task:
            return
        host = self.parent()
        task = getattr(host, "task", None)
        if task is None:
            return
        task.phase = text
        if hasattr(host, "_refresh_task_banner"):
            host._refresh_task_banner()

    def _on_job(self, result: dict) -> None:
        self._finish_owned("completed" if result.get("ok") or result.get("kind") == "detect" else "failed", result.get("text") or "")
        kind = result.get("kind")
        if kind == "detect":
            self._machine = result["machine"]
            self._ollama = result["ollama"]
            self._rec = recommend(self._machine, self._ollama, prefer=result.get("prefer") or "")
            self._render()
            self.status.setText("检测完成。")
            return
        if kind == "blocked":
            self._machine = result["machine"]
            self._rec = result["rec"]
            self._render()
            self.status.setText(result.get("text") or "现在不能下载")
            return
        if result.get("ollama") is not None and self._machine is not None:
            self._ollama = result["ollama"]
            self._rec = recommend(self._machine, self._ollama, prefer=result.get("tag") or "")
        tag = result.get("tag") or ""
        if result.get("ok") and kind == "trial" and tag:
            self._proof = (tag, OLLAMA_ORIGIN)
        elif kind in {"trial", "pull"}:
            self._proof = None
        self._render()
        text = result.get("text") or ""
        if result.get("ok") and kind == "trial":
            self.status.setText("本地 AI 已就绪。")
        else:
            self.status.setText(text or "已下载，试跑失败")

    def _on_job_failed(self, message: str) -> None:
        self._proof = None
        self._finish_owned("failed", message)
        self._render()
        self.status.setText(message)

    def _arm_task(self, phase: str) -> None:
        host = self.parent()
        task = getattr(host, "task", None)
        if task is None or getattr(task, "busy", False) or not hasattr(task, "begin"):
            self._owned_task = False
            return
        task.begin("download", "", phase=phase, cancelable=False)
        self._owned_task = True
        if hasattr(host, "_refresh_busy_ui"):
            host._refresh_busy_ui(phase)

    def _finish_owned(self, outcome: str, error: str = "") -> None:
        if not self._owned_task:
            return
        self._owned_task = False
        host = self.parent()
        task = getattr(host, "task", None)
        if task is None:
            return
        if outcome != "completed":
            task.mark_terminal(outcome, error)
        task.end("download")
        if hasattr(host, "_refresh_task_banner"):
            host._refresh_task_banner()
        if hasattr(host, "_refresh_busy_ui"):
            host._refresh_busy_ui()

    def _sync_use_button(self) -> None:
        proof = self._proof
        rec = self._rec
        ollama = self._ollama
        enabled = False
        if proof and rec is not None and rec.candidate is not None and ollama is not None and rec.reuse:
            tag, origin = proof
            enabled = (
                tag == rec.candidate.tag
                and origin == OLLAMA_ORIGIN
                and model_installed(list(ollama.models), tag)
            )
        self.btn_use.setEnabled(enabled)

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
        settings = self._settings
        apply_provider_defaults(settings, "ollama")
        settings.base_url = LOOPBACK_CHAT
        settings.model = rec.candidate.tag
        settings.provider_id = "ollama"
        settings.enabled = True
        try:
            save_settings(settings)
        except OSError as exc:
            self.status.setText(f"本地配置没有写入：{exc}")
            return
        host = self.parent()
        if host is not None and hasattr(host, "_ai_settings"):
            host._ai_settings = settings
            if hasattr(host, "_bump_assistant_config"):
                host._bump_assistant_config()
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
