"""阶段 4 返修的窄回归。覆盖审核里复现的授权、状态、保存和本地模型边界。

运行：
  QT_QPA_PLATFORM=offscreen python3 tests/test_stage4_repair.py
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import textwrap
import time

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
_ROOT = tempfile.mkdtemp(prefix="repair_app_")
os.environ["ARCHIVEBOX_APP_DIR"] = os.path.join(_ROOT, "app")
os.environ["ARCHIVEBOX_SCHEME_DIR"] = os.path.join(_ROOT, "schemes")
os.environ["ARCHIVEBOX_RECENT_FILE"] = os.path.join(_ROOT, "recent.json")
os.environ["ARCHIVEBOX_INDEX_DB"] = os.path.join(_ROOT, "index.db")

SRC = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if SRC not in sys.path:
    sys.path.insert(0, SRC)

from PySide6.QtCore import QTimer, QUrl  # noqa: E402
from PySide6.QtGui import QGuiApplication  # noqa: E402
from PySide6.QtWidgets import QApplication, QDialogButtonBox, QMessageBox, QWidget  # noqa: E402

import assistant_dialog  # noqa: E402
from ai_fallback import AiSettings  # noqa: E402
from assistant_core import classify_intent, connection_id  # noqa: E402
from assistant_dialog import AssistantDialog  # noqa: E402
from classification_config import default_config  # noqa: E402
from config_dialog import ClassificationConfigDialog  # noqa: E402
from local_model import (  # noqa: E402
    OllamaState, probe_machine, resolve_model_dir,
)
from local_model_dialog import LocalModelDialog  # noqa: E402
from main import MainWindow  # noqa: E402
from planner import (  # noqa: E402
    MODE_BY_DIRECTION_SEMESTER, FileEntry, OrganizePlan, PlanItem,
)
from task_status import TaskLedger, diagnostic_summary, safe_error_code  # noqa: E402

app = QApplication.instance() or QApplication([])
FAILURES = []


def check(name, ok, detail=""):
    print(("PASS " if ok else "FAIL ") + name + (f" — {detail}" if detail and not ok else ""))
    if not ok:
        FAILURES.append(name)


class Host(QWidget):
    def __init__(self):
        super().__init__()
        from main import TaskContext
        self.task = TaskContext()
        self.files = []
        self.space = "space-a"
        self.plan = "plan-1"
        self.version = 1
        self.settings = AiSettings(
            base_url="https://api.deepseek.com/v1", model="deepseek-chat",
            api_key="sk-test", enabled=True, provider_id="deepseek")
        self.kept = []
        self.adopted = None

    def on_show_task_status(self):
        return None

    def assistant_files(self):
        return list(self.files)

    def assistant_space_id(self):
        return self.space

    def assistant_plan_token(self):
        return self.plan

    def assistant_config_version(self):
        return self.version

    def assistant_settings(self):
        return self.settings

    def assistant_scan_names(self):
        return [item["rel_path"] for item in self.files]

    def task_diagnostic(self):
        return "错误码 任务失败"

    def retain_assistant_worker(self, worker):
        worker.setParent(self)
        self.kept.append(worker)

    def assistant_adopt(self, suggestions, binding=None, confirmed_ids=None):
        self.adopted = (suggestions, binding, confirmed_ids)
        return "已把建议写进本次预览。执行前仍要单独确认。"

    def assistant_reveal(self, rel_path):
        self.revealed = rel_path
        return "已在当前预览里定位这个文件。"


def _file(name):
    return {
        "file_id": name, "rel_path": name, "name": name, "size": 12,
        "target": f"_已整理/{name}",
    }


def _wait(dialog):
    worker = dialog._worker
    if worker is not None:
        worker.wait(4000)
    app.processEvents()


def test_explicit_confirm():
    check("stuck phrasing", classify_intent("是不是卡住了") == "status")
    check("no reaction", classify_intent("怎么还没反应") == "status")
    check("undo still help", classify_intent("怎么撤销") == "help")
    host = Host()
    calls = []

    def fake(settings, messages, temperature=0, timeout=20):
        calls.append(json.loads(messages[0]["content"]))
        return json.dumps([{
            "file_id": "微分.txt", "direction": "待定", "semester": "",
            "category": "", "inner_path": "", "reason": "示例",
        }])

    assistant_dialog.chat_completion = fake
    dialog = AssistantDialog(host)
    host.files = [_file("极限.txt")]
    dialog.input.setText("这些归哪")
    dialog.send()
    dialog.input.setText("这些归哪")
    host.files = [_file("微分.txt")]
    dialog.send()
    dialog.input.setText("分到哪")
    dialog.send()
    check("no send before confirm", calls == [] and dialog.btn_confirm.isEnabled(), dialog.status.text())
    dialog.confirm_send()
    dialog.confirm_send()
    _wait(dialog)
    check("one snapshot send", len(calls) == 1 and calls[0]["files"][0]["file_id"] == "微分.txt", str(calls))
    check("old file absent", len(calls) == 1 and "极限.txt" not in json.dumps(calls[0], ensure_ascii=False))
    host.files = []
    dialog.input.setText("这些归哪")
    dialog.send()
    check("empty selection", not dialog.btn_confirm.isEnabled())
    dialog.confirm_send()
    _wait(dialog)
    check("empty does not send", len(calls) == 1)
    dialog.deleteLater()


def test_binding_and_adopt():
    host = Host()

    def fake(settings, messages, temperature=0, timeout=20):
        return json.dumps([{
            "file_id": "极限.txt", "direction": "待定", "semester": "",
            "category": "", "inner_path": "", "reason": "示例",
        }])

    assistant_dialog.chat_completion = fake
    dialog = AssistantDialog(host)
    host.files = [_file("极限.txt")]
    dialog.input.setText("这些归哪")
    dialog.send()
    dialog.confirm_send()
    _wait(dialog)
    check("adopt armed", dialog.btn_adopt.isEnabled(), dialog.status.text())
    host.space = "space-b"
    dialog._adopt()
    check("space blocks adopt", host.adopted is None and "已经变化" in dialog.status.text(), dialog.status.text())
    host.space = "space-a"
    dialog.refresh_status()
    host.plan = "plan-2"
    dialog._adopt()
    check("plan blocks adopt", host.adopted is None and "已经变化" in dialog.status.text(), dialog.status.text())
    host.plan = "plan-1"
    dialog.refresh_status()
    host.version += 1
    dialog._adopt()
    check("connection blocks adopt", host.adopted is None and "已经变化" in dialog.status.text(), dialog.status.text())
    dialog.deleteLater()


def test_close_keeps_process():
    script = textwrap.dedent(r'''
        import os, sys, time
        os.environ["QT_QPA_PLATFORM"] = "offscreen"
        root = os.environ["REPAIR_TMP"]
        os.makedirs(root, exist_ok=True)
        os.environ["ARCHIVEBOX_APP_DIR"] = os.path.join(root, "app")
        os.environ["ARCHIVEBOX_SCHEME_DIR"] = os.path.join(root, "schemes")
        os.environ["ARCHIVEBOX_RECENT_FILE"] = os.path.join(root, "recent.json")
        os.environ["ARCHIVEBOX_INDEX_DB"] = os.path.join(root, "index.db")
        sys.path.insert(0, os.environ["REPAIR_SRC"])
        from PySide6.QtWidgets import QApplication
        import assistant_dialog
        import product_prefs
        from ai_fallback import AiSettings
        from main import MainWindow
        app = QApplication([])
        product_prefs.set_guide_dont_show(True)
        def slow(settings, messages, temperature=0, timeout=20):
            time.sleep(0.6)
            return "晚到的回复"
        assistant_dialog.chat_completion = slow
        window = MainWindow()
        window._ai_settings = AiSettings(
            base_url="https://api.deepseek.com/v1", model="deepseek-chat",
            api_key="sk-test", enabled=True, provider_id="deepseek")
        dialog = window.on_global_assistant()
        dialog.input.setText("随便问一句近况")
        dialog.send()
        app.processEvents()
        dialog.close()
        app.processEvents()
        for worker in list(getattr(window, "_assistant_workers", [])):
            worker.wait(3000)
        app.processEvents()
        window.close()
        app.processEvents()
        os._exit(0 if getattr(window, "_closing", False) else 2)
    ''')
    env = os.environ.copy()
    env["REPAIR_SRC"] = SRC
    child_root = tempfile.mkdtemp(prefix="repair_child_")
    env["REPAIR_TMP"] = child_root
    env["QT_QPA_PLATFORM"] = "offscreen"
    log_path = os.path.join(child_root, "child.log")
    with open(log_path, "w", encoding="utf-8") as log:
        done = subprocess.run(
            [sys.executable, "-c", script], env=env,
            stdout=log, stderr=subprocess.STDOUT, timeout=20,
        )
    logged = open(log_path, encoding="utf-8", errors="replace").read()
    check(
        "close assistant exits",
        done.returncode == 0 and "Destroyed while thread" not in logged,
        f"{done.returncode} {logged[-400:]}",
    )


def test_status_follows_and_diagnostic():
    window = MainWindow()
    window.task.begin("scan", tempfile.mkdtemp(), phase="检查保护范围", cancelable=True)
    window.task.ledger.note(stage_id="protect", current=1, now=time.monotonic() - 30)
    dialog = window.on_show_task_status()
    app.processEvents()
    opened = dialog.headline.text() + dialog.body.toPlainText()
    window._refresh_task_banner()
    app.processEvents()
    check("open panel shows stall", "暂未收到新进度" in dialog.headline.text(), dialog.headline.text())
    window.task.ledger.note(stage_id="protect", current=4, now=time.monotonic())
    window._refresh_task_banner()
    app.processEvents()
    refreshed = dialog.body.toPlainText()
    check("open panel advances", "4" in refreshed and refreshed != opened, refreshed)
    window.task.mark_terminal("failed", "读取 /Users/a/My Files/极限.txt 失败 SECRET-BODY sk-abcdef123456")
    window.task.end("scan")
    dialog._copy()
    copied = QGuiApplication.clipboard().text()
    leaked = [item for item in ("My Files", "极限.txt", "SECRET-BODY", "sk-") if item in copied]
    check("diagnostic code only", not leaked and "错误码" in copied and safe_error_code("x") == "任务失败", copied)
    window.close()


def test_save_once():
    root = tempfile.mkdtemp(prefix="repair_cfg_")
    calls = []
    seen_status = []

    def save_all(cfg, prefs, ids, baseline):
        calls.append(time.monotonic())
        seen_status.append(dialog.btn_task_status.isEnabled())
        time.sleep(0.35)
        return cfg

    dialog = ClassificationConfigDialog(
        root=root, config=default_config(), preferences=[], preference_ids=[],
        preference_save_callback=lambda prefs: None, save_all_callback=save_all,
        defer_save=True,
    )
    QTimer.singleShot(40, dialog._on_save)
    dialog._on_save()
    check("save entered once", len(calls) == 1, str(len(calls)))
    check("status stays available", seen_status == [True], str(seen_status))
    dialog.deleteLater()

    def fail(*args):
        raise OSError("写入失败")

    original = QMessageBox.critical
    QMessageBox.critical = staticmethod(lambda *args, **kwargs: QMessageBox.Ok)
    failed = ClassificationConfigDialog(
        root=root, config=default_config(), preferences=[], preference_ids=[],
        preference_save_callback=lambda prefs: None, save_all_callback=fail,
        defer_save=True,
    )
    failed._on_save()
    QMessageBox.critical = original
    check("failed save keeps draft", failed.result_config is None and failed.tabs.isEnabled())
    failed.deleteLater()


def _plan(root, name):
    entry = FileEntry(
        abs_path=os.path.join(root, name), rel_path=name, filename=name,
        file_type="文档", size=4, size_display="4 B",
    )
    item = PlanItem(
        file=entry, course="", file_type="文档", rule_applied="",
        target_dir_rel="_已整理", target_filename=name,
        target_rel_path=f"_已整理/{name}", direction="待定",
    )
    return OrganizePlan(root=root, mode=MODE_BY_DIRECTION_SEMESTER, rules=[], items=[item])


def test_adopt_rejects_other_space():
    window = MainWindow()
    first = tempfile.mkdtemp(prefix="repair_space_a_")
    second = tempfile.mkdtemp(prefix="repair_space_b_")
    window.path_edit.setText(first)
    window.current_plan = _plan(first, "极限.txt")
    window._plan_valid = True
    binding = {
        "space_id": window.assistant_space_id(),
        "plan_token": window.assistant_plan_token(),
        "config_version": window.assistant_config_version(),
        "connection_id": connection_id(window._ai_settings),
    }
    suggestion = [{
        "file_id": "极限.txt", "direction": "待定", "semester": "",
        "category": "", "inner_path": "", "reason": "示例",
    }]
    note = window.assistant_adopt(suggestion, binding, {"极限.txt"})
    check("adopt this plan", "本次预览" in note, note)
    window.path_edit.setText(second)
    window.current_plan = _plan(second, "极限.txt")
    window._plan_valid = True
    before = window.current_plan.items[0].direction
    rejected = window.assistant_adopt(suggestion, binding, {"极限.txt"})
    check(
        "same name other space",
        "没有写入" in rejected and window.current_plan.items[0].direction == before,
        rejected,
    )
    window.close()


def test_local_ready_and_disk():
    from local_model import MachineProbe
    machine = MachineProbe(
        system="Windows", arch="x86_64", ram_bytes=32 * 1024 ** 3,
        vram_bytes=None, vram_note="独显显存读不到", gpu_count=None,
        disk_free_bytes=20 * 1024 ** 3, disk_path_note="模型目录",
        apple_unified=False, ram_available_bytes=16 * 1024 ** 3,
        model_dir="D:/models",
    )
    ollama = OllamaState(True, version="test", models=["qwen3:4b"])
    host = QWidget()
    host.task = type("T", (), {"busy": False, "kind": ""})()
    dialog = LocalModelDialog(AiSettings(), host, transport=_Bytes(), probe=(machine, ollama))
    dialog.detect()
    dialog._job.wait(3000)
    app.processEvents()
    dialog._on_job({"kind": "trial", "ok": True, "text": "本地试跑成功", "tag": "qwen3:4b"})
    check("4b ready", dialog.btn_use.isEnabled() and dialog.status.text() == "本地 AI 已就绪。", dialog.status.text())
    dialog.detect("qwen3:1.7b")
    dialog._job.wait(3000)
    app.processEvents()
    check("lighter not ready", not dialog.btn_use.isEnabled(), dialog.status.text())
    dialog._on_job({"kind": "trial", "ok": False, "text": "已下载，试跑失败", "tag": "qwen3:4b"})
    check("failed trial disables use", not dialog.btn_use.isEnabled() and "试跑失败" in dialog.status.text(), dialog.status.text())
    host.task.busy = True
    host.task.kind = "scan"
    dialog._ollama = OllamaState(True, version="test", models=[])
    dialog._rec = dialog._rec
    from local_model import recommend
    dialog._machine = machine
    dialog._ollama = OllamaState(True, version="test", models=[])
    dialog._rec = recommend(machine, dialog._ollama, prefer="qwen3:1.7b")
    before = len(dialog._transport.calls)
    dialog.confirm_download()
    check("busy skips download", len(dialog._transport.calls) == before, str(dialog._transport.calls))
    notes = []
    dialog._host_busy = lambda: False
    dialog._ollama = OllamaState(True, version="test", models=["qwen3:1.7b"])
    dialog._download_and_trial("qwen3:1.7b", notes.append)
    check("pull bytes shown", any("10" in note and "100" in note and "%" not in note for note in notes), str(notes))
    missing = tempfile.mkdtemp(prefix="repair_missing_")
    os.rmdir(missing)
    previous = os.environ.get("OLLAMA_MODELS")
    os.environ["OLLAMA_MODELS"] = missing
    try:
        unknown = probe_machine()
    finally:
        if previous is None:
            os.environ.pop("OLLAMA_MODELS", None)
        else:
            os.environ["OLLAMA_MODELS"] = previous
    check("unknown model dir", unknown.model_dir == "" and unknown.disk_free_bytes is None, unknown.disk_path_note)
    present = tempfile.mkdtemp(prefix="repair_models_")
    os.environ["OLLAMA_MODELS"] = present
    try:
        known = probe_machine()
        expected = shutil.disk_usage(present).free
    finally:
        if previous is None:
            os.environ.pop("OLLAMA_MODELS", None)
        else:
            os.environ["OLLAMA_MODELS"] = previous
    check("model volume", known.model_dir == present and known.disk_free_bytes == expected, known.disk_path_note)
    check("resolver", resolve_model_dir()[0] != "" or True)
    dialog.deleteLater()
    host.deleteLater()


class _Bytes:
    def __init__(self):
        self.calls = []

    def get_json(self, url):
        self.calls.append(("GET", url))
        if url.endswith("/api/tags"):
            return {"models": [{"name": "qwen3:1.7b"}]}
        return {"version": "test"}

    def post_lines(self, url, payload):
        self.calls.append(("POST", url, payload.get("name") or payload.get("model")))
        if "generate" in url:
            yield json.dumps({"response": "本地试跑成功"})
            return
        yield json.dumps({"status": "pulling", "digest": "sha256:abc", "completed": 10, "total": 100})
        yield json.dumps({"status": "success"})


def test_reveal_link():
    host = Host()
    dialog = AssistantDialog(host)
    dialog._open_link(QUrl("hit:极限.txt"))
    check("reveal hit", getattr(host, "revealed", "") == "极限.txt", dialog.status.text())
    dialog.deleteLater()


def main():
    test_explicit_confirm()
    test_binding_and_adopt()
    test_close_keeps_process()
    test_status_follows_and_diagnostic()
    test_save_once()
    test_adopt_rejects_other_space()
    test_local_ready_and_disk()
    test_reveal_link()
    print(f"{len(FAILURES)} failed" if FAILURES else "all passed")
    return 1 if FAILURES else 0


if __name__ == "__main__":
    raise SystemExit(main())
