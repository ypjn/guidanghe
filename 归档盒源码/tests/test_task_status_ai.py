"""任务状态、全局助手和本地模型的离屏回归。

运行：
  QT_QPA_PLATFORM=offscreen python3 tests/test_task_status_ai.py
"""

from __future__ import annotations

import inspect
import json
import os
import sys
import tempfile
import threading
import time

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ["ARCHIVEBOX_APP_DIR"] = tempfile.mkdtemp(prefix="task_ai_app_")
os.environ["ARCHIVEBOX_SCHEME_DIR"] = tempfile.mkdtemp(prefix="task_ai_scheme_")
os.environ["ARCHIVEBOX_RECENT_FILE"] = tempfile.mktemp(prefix="task_ai_recent_")
os.environ["ARCHIVEBOX_INDEX_DB"] = tempfile.mktemp(prefix="task_ai_index_")

SRC = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if SRC not in sys.path:
    sys.path.insert(0, SRC)

from PySide6.QtWidgets import QApplication, QWidget  # noqa: E402

import ai_consult_dialog  # noqa: E402
import assistant_dialog  # noqa: E402
from ai_fallback import AiSettings  # noqa: E402
from assistant_core import (  # noqa: E402
    find_in_space, handle_turn, parse_suggestions,
)
import local_model  # noqa: E402
from local_model import (  # noqa: E402
    JOB_HTTP_TIMEOUT_S, MachineProbe, OllamaState, PROBE_HTTP_TIMEOUT_S,
    next_action, pull_model, recommend, trial_model,
)
from local_model_dialog import LocalModelDialog  # noqa: E402
from main import MainWindow, TaskContext, _FnWorker  # noqa: E402
from task_status import TaskLedger, diagnostic_summary, render_status  # noqa: E402
from utils import sha256_file  # noqa: E402

app = QApplication.instance() or QApplication([])
FAILURES = []


def check(name, ok, detail=""):
    print(("PASS " if ok else "FAIL ") + name + (f" — {detail}" if detail and not ok else ""))
    if not ok:
        FAILURES.append(name)


def test_status_words():
    ledger = TaskLedger()
    now = 100.0
    head, detail = render_status(ledger.view(), now)
    check("idle", head == "空闲" and "%" not in head + detail)

    ledger.begin(kind="scan", stage_id="enumerate", now=now)
    ledger.note(current=12, now=now + 1)
    head, detail = render_status(ledger.view(), now + 1)
    check("unknown total", "已发现 12" in head and "%" not in head + detail, head)

    ledger.note(stage_id="fingerprint", current=2, total=4, now=now + 2)
    head, detail = render_status(ledger.view(), now + 2)
    check("known total", "2" in detail and "4" in detail and "%" not in head + detail, head + detail)

    ledger.note_bytes(100, 400, now=now + 3)
    head, detail = render_status(ledger.view(), now + 3)
    check("bytes", "100" in detail and "400" in detail and "%" not in detail, detail)

    ledger.note(stage_id="ai", wait_reason="ai", now=now + 4)
    head, _ = render_status(ledger.view(), now + 4)
    check("ai wait", head == "等待 AI 响应", head)

    quiet = TaskLedger()
    quiet.begin(kind="scan", stage_id="enumerate", now=now)
    quiet.note(current=1, now=now)
    head, detail = render_status(quiet.view(), now + 20, stale_after=8)
    check("silence", "暂未收到新进度" in head and "仍在前进" not in head + detail, head)

    ledger.request_cancel()
    head, detail = render_status(ledger.view(), now + 5)
    check("cancel requested", "已请求取消" in head and "已取消" not in head, head)
    ledger.finish("cancelled", now=now + 6)
    head, _ = render_status(ledger.view(), now + 6)
    check("cancel acked", head.startswith("已取消"), head)

    failed = TaskLedger()
    failed.begin(kind="plan", stage_id="preview", now=now)
    failed.finish("failed", "读取 /Users/secret/a.txt 失败 sk-abcdefg123456", now=now + 1)
    head, _ = render_status(failed.view(), now + 1)
    text = diagnostic_summary(failed.view(), commit="abc", system="Darwin", now=now + 1)
    check("failed redacted", "失败" in head and "/Users/" not in text and "sk-" not in text, text)
    check("no percent anywhere", "%" not in head + text)


def test_drop_old_and_heartbeat():
    ledger = TaskLedger()
    first = ledger.begin(kind="scan", stage_id="enumerate", now=1)
    second = ledger.begin(kind="plan", stage_id="cache", now=2)
    check("old id ignored", ledger.note(task_id=first, current=9, now=3) is False)
    check("new id kept", ledger.view().task_id == second and ledger.view().current == 0)
    before = ledger.view().last_progress_mono
    ledger.note_ui(50)
    check("heartbeat", ledger.view().last_progress_mono == before and ledger.view().ui_heartbeat_mono == 50)


def test_plan_reports_bytes():
    from planner import DEFAULT_COURSE_RULES, MODE_BY_TYPE, generate_plan
    from scanner import scan_directory
    root = tempfile.mkdtemp(prefix="task_plan_")
    with open(os.path.join(root, "a.txt"), "w", encoding="utf-8") as handle:
        handle.write("hello")
    stages = []
    scan = scan_directory(root, stage_cb=lambda stage, cur, total: stages.append(stage))
    seen = []
    plan = generate_plan(
        scan, MODE_BY_TYPE, DEFAULT_COURSE_RULES,
        byte_cb=lambda rel, done, total: seen.append((done, total)))
    check("scan stages", "enumerate" in stages and "protect" in stages, str(stages))
    check("plan bytes", plan.total >= 1 and bool(seen), str(seen[:1]))


def test_hash_cancel_and_progress():
    folder = tempfile.mkdtemp(prefix="task_hash_")
    path = os.path.join(folder, "slow.bin")
    with open(path, "wb") as handle:
        handle.write(b"a" * (512 * 1024))
    seen = []
    digest = sha256_file(path, progress_cb=lambda done, total: seen.append((done, total)))
    check("hash progress", bool(digest) and seen and seen[-1][0] == 512 * 1024, str(seen[-1] if seen else None))
    cancel = threading.Event()
    cancel.set()
    stopped = sha256_file(path, cancel_event=cancel)
    check("hash cancel", stopped is None)


def test_assistant_core():
    status = handle_turn("卡了吗", status_text="扫描中 · 已发现 3 个文件", status_detail="已用 2 秒")
    check("status local", status.intent == "status" and status.cloud is False and status.payload is None)
    help_reply = handle_turn("怎么撤销", status_text="空闲")
    check("help action", help_reply.intent == "help" and help_reply.action == "open_undo" and not help_reply.cloud)
    files = [{"file_id": "a.txt", "rel_path": "a.txt", "name": "a.txt", "size": 4, "target": "课程/作业"}]
    preview = handle_turn("这些归哪", status_text="空闲", files=files, confirmed=False)
    check("classify preview", preview.cloud is False and preview.payload is None and "a.txt" in preview.text)
    sent = handle_turn(
        "这些归哪", status_text="空闲", files=files, confirmed=True, include_diagnostic=False)
    check("classify payload", sent.cloud and sent.payload["files"] == files and "diagnostic" not in sent.payload)
    try:
        parse_suggestions(json.dumps([{
            "file_id": "other.txt", "direction": "课程", "semester": "2024秋",
            "category": "作业", "inner_path": "", "reason": "x", "delete": True,
        }]), {"a.txt"})
        rejected = False
    except ValueError:
        rejected = True
    check("reject extra", rejected)
    try:
        parse_suggestions(json.dumps([{
            "file_id": "a.txt", "direction": "课程", "semester": "..",
            "category": "", "inner_path": "", "reason": "",
        }]), {"a.txt"})
        path_rejected = False
    except ValueError:
        path_rejected = True
    check("reject path", path_rejected)
    none = find_in_space("作业", space_id="")
    check("no space", none["ok"] is False and none["hits"] == [])
    one = find_in_space("找 作业", space_id="s1", names=["课程/作业.txt", "其他/笔记.txt"])
    check("name fallback", [hit["rel_path"] for hit in one["hits"]] == ["课程/作业.txt"], str(one))
    other = find_in_space("作业", space_id="s2", names=["课程/作业.txt"])
    check("space switch", other["hits"] and other["hits"][0]["space_id"] == "s2")


class _Transport:
    def __init__(self, models=None, fail_trial=False, drop=False):
        self.calls = []
        self.models = models or []
        self.fail_trial = fail_trial
        self.drop = drop

    def get_json(self, url):
        self.calls.append(("GET", url))
        if url.endswith("/api/version"):
            return {"version": "test"}
        if url.endswith("/api/tags"):
            return {"models": [{"name": name} for name in self.models]}
        raise AssertionError(url)

    def post_lines(self, url, payload):
        self.calls.append(("POST", url, payload.get("name") or payload.get("model")))
        if self.drop:
            raise ConnectionError("进程退出")
        if "generate" in url:
            yield json.dumps({"response": "" if self.fail_trial else "本地试跑成功"})
            return
        yield json.dumps({"status": "success", "digest": "sha256:abc", "completed": 10, "total": 10})


def _probe(**kwargs):
    base = dict(
        system="Darwin", arch="arm64", ram_bytes=16 * 1024 ** 3,
        vram_bytes=None, vram_note="独显显存读不到", gpu_count=None,
        disk_free_bytes=20 * 1024 ** 3, disk_path_note="目标磁盘剩余空间",
        apple_unified=True,
    )
    base.update(kwargs)
    return MachineProbe(**base)


def test_local_model():
    offline = OllamaState(False, error="连不上")
    rec = recommend(_probe(), offline)
    check("no runtime", next_action(offline, rec) == "install" and rec.candidate.tag == "qwen3:1.7b")
    check("reason punctuation", "。。" not in rec.reason, rec.reason)
    present = OllamaState(True, version="test", models=["qwen3:4b"])
    reused = recommend(_probe(), present)
    check("reuse", reused.reuse and reused.candidate.tag == "qwen3:4b" and next_action(present, reused) == "trial")
    low = recommend(_probe(disk_free_bytes=1000), OllamaState(True, version="test"))
    check("low disk", bool(low.blocked) and next_action(OllamaState(True, version="t"), low) == "blocked", low.blocked)
    unknown = recommend(_probe(ram_bytes=None, vram_bytes=None), OllamaState(True, version="t"))
    check("unknown ram", "内存读不到" in unknown.reason and unknown.candidate.tag == "qwen3:1.7b")
    multi = recommend(_probe(gpu_count=2, vram_bytes=None), OllamaState(True, version="t"))
    check("multi gpu", "2" in multi.reason and multi.candidate.tag == "qwen3:1.7b")
    transport = _Transport()
    try:
        pull_model("qwen3:1.7b", transport, confirmed=False)
        denied = False
    except PermissionError:
        denied = True
    check("no pull before confirm", denied and not any(call[0] == "POST" for call in transport.calls))
    state = pull_model("qwen3:1.7b", transport, confirmed=True)
    check("pull after confirm", state.success and any(call[0] == "POST" for call in transport.calls))
    bad = _Transport(fail_trial=True)
    ok, text = trial_model("qwen3:1.7b", bad)
    check("trial fail keeps message", ok is False and text == "已下载，试跑失败", text)
    dropped = _Transport(drop=True)
    state = pull_model("qwen3:1.7b", dropped, confirmed=True)
    check("process exit", state.success is False and "中断" in state.error, state.error)
    seen = []

    class _Body:
        def read(self):
            return b'{"version":"1"}'

        def __iter__(self):
            yield b'{"response":"ok"}\n'

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

    def fake_urlopen(request, timeout=None):
        seen.append((request.full_url, timeout))
        if request.full_url.endswith("/api/tags"):
            class _Tags(_Body):
                def read(self):
                    return b'{"models":[]}'
            return _Tags()
        return _Body()

    original = local_model.urllib.request.urlopen
    local_model.urllib.request.urlopen = fake_urlopen
    try:
        transport = local_model.HttpTransport(
            timeout=PROBE_HTTP_TIMEOUT_S, long_timeout=JOB_HTTP_TIMEOUT_S)
        local_model.probe_ollama(transport)
        list(transport.post_lines(local_model.OLLAMA_GENERATE, {"model": "qwen3:1.7b"}))
    finally:
        local_model.urllib.request.urlopen = original
    probe_waits = [item[1] for item in seen if "/api/generate" not in item[0]]
    job_waits = [item[1] for item in seen if item[0].endswith("/api/generate")]
    check("probe stays short", probe_waits == [PROBE_HTTP_TIMEOUT_S, PROBE_HTTP_TIMEOUT_S], str(seen))
    check("generate waits for cold start", job_waits == [JOB_HTTP_TIMEOUT_S], str(seen))


def test_trial_status_survives_refresh():
    dialog = LocalModelDialog(
        AiSettings(),
        transport=_Transport(),
        probe=(_probe(), OllamaState(True, version="test", models=["qwen3:1.7b"])),
    )
    dialog.detect()
    dialog._on_job({"kind": "trial", "ok": True, "text": "本地试跑成功", "tag": "qwen3:1.7b"})
    check("ready stays", dialog.status.text() == "本地 AI 已就绪。", dialog.status.text())
    check("use after ready", dialog.btn_use.isEnabled())
    dialog.btn_use.setEnabled(False)
    dialog._on_job({"kind": "trial", "ok": False, "text": "已下载，试跑失败", "tag": "qwen3:1.7b"})
    check("trial fail stays", dialog.status.text() == "已下载，试跑失败", dialog.status.text())
    dialog._on_job_failed("试跑没有连上本机服务：timed out")
    check("disconnect stays", dialog.status.text() == "试跑没有连上本机服务：timed out", dialog.status.text())
    bare = LocalModelDialog(AiSettings())
    check(
        "dialog splits timeouts",
        bare._transport.timeout == PROBE_HTTP_TIMEOUT_S
        and bare._transport.long_timeout == JOB_HTTP_TIMEOUT_S,
    )
    seen_timeout = []

    def capture(settings, messages, temperature=0, timeout=20):
        seen_timeout.append(timeout)
        return "ok"

    original_chat = assistant_dialog.chat_completion
    assistant_dialog.chat_completion = capture
    try:
        local = AiSettings(
            provider_id="ollama", base_url="http://127.0.0.1:11434/v1",
            model="qwen3:1.7b", enabled=True)
        cloud = AiSettings(
            base_url="https://api.deepseek.com/v1", model="deepseek-chat",
            api_key="sk-test", enabled=True)
        assistant_dialog._CloudWorker(local, {"q": "试跑"}, 1).run()
        assistant_dialog._CloudWorker(cloud, {"q": "进度"}, 2).run()
    finally:
        assistant_dialog.chat_completion = original_chat
    check("local chat waits", seen_timeout[:1] == [JOB_HTTP_TIMEOUT_S], str(seen_timeout))
    check("cloud chat stays short", seen_timeout[1:] == [20], str(seen_timeout))
    dialog.deleteLater()
    bare.deleteLater()


def test_consult_does_not_auto_scan():
    source = inspect.getsource(ai_consult_dialog.AiConsultDialog.__init__)
    check("consult waits", "self.start_scan_and_analyze()" not in source)


def test_window_status_while_blocked():
    root = tempfile.mkdtemp(prefix="task_win_")
    os.makedirs(root, exist_ok=True)
    with open(os.path.join(root, "note.txt"), "w", encoding="utf-8") as handle:
        handle.write("普通说明")
    window = MainWindow()
    window.path_edit.setText(root)
    window.task.begin("scan", root, phase="扫描中", cancelable=True)
    window.task.ledger.note(stage_id="enumerate", current=3, now=time.monotonic())
    window._refresh_task_banner()
    worker = _FnWorker(lambda: time.sleep(1.2), window)
    worker.start()
    started = time.monotonic()
    dialog = window.on_show_task_status()
    app.processEvents()
    elapsed = time.monotonic() - started
    text = dialog.body.toPlainText() if dialog is not None else ""
    check("status under 1s", elapsed < 1.0 and dialog is not None and dialog.isVisible(), f"{elapsed:.3f}s")
    check("status snapshot", "扫描" in dialog.headline.text() and "路径" not in text and root not in text, dialog.headline.text())
    worker.wait(3000)
    window.task.mark_terminal("completed")
    window.task.end("scan")

    calls = []

    def fake_chat(settings, messages, temperature=0, timeout=20):
        calls.append(messages)
        time.sleep(0.4)
        return json.dumps([{
            "file_id": "note.txt", "direction": "待定", "semester": "",
            "category": "", "inner_path": "", "reason": "示例",
        }])

    assistant_dialog.chat_completion = fake_chat
    window._ai_settings = AiSettings(
        base_url="https://api.deepseek.com/v1", model="deepseek-chat",
        api_key="sk-test-key", enabled=True, provider_id="deepseek")
    assistant = window.on_global_assistant()
    assistant.input.setText("卡了吗")
    assistant.send()
    app.processEvents()
    check("progress question no cloud", calls == [] and "没有为此联网" in assistant.transcript.toPlainText())
    assistant.input.setText("这些归哪")
    assistant.send()
    app.processEvents()
    check("unconfirmed no cloud", calls == [])
    window.close()


def test_settings_loopback_without_key():
    from ai_settings_dialog import AiSettingsDialog
    host = QWidget()
    settings = AiSettings(provider_id="ollama", base_url="http://127.0.0.1:11434/v1", model="qwen3:1.7b")
    dialog = AiSettingsDialog(settings, host)
    dialog.enabled_check.setChecked(True)
    dialog._on_save()
    saved = dialog.result_settings()
    check("ollama without key", saved.enabled and saved.api_key == "" and saved.ready())
    host.deleteLater()


def main():
    test_status_words()
    test_drop_old_and_heartbeat()
    test_hash_cancel_and_progress()
    test_assistant_core()
    test_local_model()
    test_trial_status_survives_refresh()
    test_consult_does_not_auto_scan()
    test_window_status_while_blocked()
    test_settings_loopback_without_key()
    print(f"{len(FAILURES)} failed" if FAILURES else "all passed")
    return 1 if FAILURES else 0


if __name__ == "__main__":
    raise SystemExit(main())


# ---- 接入 unittest：把本文件当黑盒脚本执行，退出码即结论（见 tests/_legacy_case.py）----
try:
    from ._legacy_case import LegacyScriptCase as _LegacyScriptCase
except ImportError:  # 直接执行本文件时没有包上下文
    from _legacy_case import LegacyScriptCase as _LegacyScriptCase


class ScriptTests(_LegacyScriptCase):
    script = __file__
