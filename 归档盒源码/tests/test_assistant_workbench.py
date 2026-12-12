"""AI 文件工作台：确认快照、旧结果、关闭线程、本地查找和草案。

运行：
  QT_QPA_PLATFORM=offscreen python3 tests/test_assistant_workbench.py
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import time

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ["ARCHIVEBOX_APP_DIR"] = tempfile.mkdtemp(prefix="wb_app_")
os.environ["ARCHIVEBOX_SCHEME_DIR"] = tempfile.mkdtemp(prefix="wb_scheme_")
os.environ["ARCHIVEBOX_RECENT_FILE"] = tempfile.mktemp(prefix="wb_recent_")
os.environ["ARCHIVEBOX_INDEX_DB"] = tempfile.mktemp(prefix="wb_index_")

SRC = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if SRC not in sys.path:
    sys.path.insert(0, SRC)

from PySide6.QtCore import QTimer  # noqa: E402
from PySide6.QtGui import QGuiApplication  # noqa: E402
from PySide6.QtWidgets import QApplication, QDialogButtonBox  # noqa: E402

import assistant_dialog  # noqa: E402
from ai_fallback import AiSettings  # noqa: E402
from ai_settings_dialog import AiSettingsDialog  # noqa: E402
from assistant_core import (  # noqa: E402
    classify_intent, explain_files, find_in_space, payload_from_snapshot,
    model_draft, same_scope, stamp_files,
)
from assistant_tasks import (  # noqa: E402
    BUILTIN_TEMPLATES, public_template, usage_summary, usage_text,
)
from assistant_core import SendSnapshot  # noqa: E402
from classification_config import default_config  # noqa: E402
from config_dialog import ClassificationConfigDialog  # noqa: E402
from executor import execute_plan, undo_latest_batch  # noqa: E402
from main import MainWindow  # noqa: E402
from planner import (  # noqa: E402
    DEFAULT_COURSE_RULES, MODE_BY_DIRECTION_SEMESTER, generate_plan,
)
from scanner import scan_directory  # noqa: E402
from storage import Storage  # noqa: E402
from task_status import diagnostic_summary  # noqa: E402
from utils import sha256_file  # noqa: E402

app = QApplication.instance() or QApplication([])
FAILURES = []


def check(name, ok, detail=""):
    print(("PASS " if ok else "FAIL ") + name + (f" — {detail}" if detail and not ok else ""))
    if not ok:
        FAILURES.append(name)


def wait_until(pred, seconds=3.0):
    end = time.time() + seconds
    while time.time() < end:
        app.processEvents()
        if pred():
            return True
        time.sleep(0.02)
    app.processEvents()
    return bool(pred())


def ready_settings():
    return AiSettings(
        base_url="https://api.deepseek.com/v1",
        model="deepseek-chat",
        api_key="sk-test-key",
        enabled=True,
        provider_id="deepseek",
    )


def sample_plan(root):
    os.makedirs(root, exist_ok=True)
    with open(os.path.join(root, "极限.txt"), "w", encoding="utf-8") as handle:
        handle.write("极限")
    with open(os.path.join(root, "实验报告.txt"), "w", encoding="utf-8") as handle:
        handle.write("流水线冒险\n实验要求甲\n")
    scan = scan_directory(root)
    plan = generate_plan(scan, MODE_BY_DIRECTION_SEMESTER, DEFAULT_COURSE_RULES)
    for item in plan.items:
        item.semester = "2026秋"
        item.selected = True
    return plan


def test_intents_and_lookup():
    check("stuck phrase", classify_intent("是不是卡住了") == "status")
    check("no reaction", classify_intent("怎么还没反应") == "status")
    check("undo still help", classify_intent("怎么撤销") == "help")
    quoted = find_in_space(
        "找出这学期与「流水线冒险」有关的资料",
        space_id="s1",
        names=["课程/流水线冒险.txt", "其他/笔记.txt"],
    )
    check(
        "quoted lookup",
        [hit["rel_path"] for hit in quoted["hits"]] == ["课程/流水线冒险.txt"],
        str(quoted),
    )
    left = find_in_space("极限", space_id="A", names=["极限.txt"])
    right = find_in_space("极限", space_id="B", names=["极限.txt"])
    check(
        "same name two spaces",
        left["hits"][0]["space_id"] == "A" and right["hits"][0]["space_id"] == "B",
    )
    text = explain_files(
        [
            {"file_id": "a.txt", "name": "a.txt", "target": "待定"},
            {"file_id": "b.txt", "name": "b.txt", "target": "待定"},
        ],
        [
            {"file_id": "a.txt", "excerpt": "要求甲", "status": "本地摘录", "location": "正文开头"},
            {"file_id": "b.txt", "status": "无法解析正文", "note": "没有索引位置"},
        ],
    )
    check("two excerpts", "要求甲" in text and "无法解析正文" in text and "b.txt" in text, text)


def test_snapshot_rejects_escape_and_secret():
    snap = SendSnapshot(
        space_id="s", plan_seq=1, plan_revision=1, config_version=1,
        connection_id="cloud|deepseek|m|https://example", question="归类",
        diagnostic=False, files=stamp_files([{
            "file_id": "../secret.txt", "rel_path": "../secret.txt",
            "name": "secret.txt", "size": 1, "target": "待定",
        }], "s"), draft_version=1,
    )
    try:
        payload_from_snapshot(snap)
        escaped = False
    except ValueError:
        escaped = True
    check("reject escaped path", escaped)
    secret = SendSnapshot(
        space_id="s", plan_seq=1, plan_revision=1, config_version=1,
        connection_id="none", question="key sk-abcdefg123456",
        diagnostic=False, files=tuple(), draft_version=1,
    )
    try:
        payload_from_snapshot(secret)
        blocked = False
    except ValueError:
        blocked = True
    check("reject key in question", blocked)


def test_status_panel_follows_and_diagnostic_is_safe():
    window = MainWindow()
    ledger = window.task.ledger
    now = time.monotonic()
    ledger.begin(kind="scan", stage_id="protect", now=now)
    ledger.note(stage_id="protect", current=1, now=now)
    dialog = window.on_show_task_status()
    app.processEvents()
    ledger.note(stage_id="protect", current=9, now=time.monotonic())
    time.sleep(0.45)
    app.processEvents()
    shown = dialog.headline.text() + "\n" + dialog.detail.text()
    check("open panel follows", "9" in shown, shown)
    ledger.finish("failed", "读取 /Users/secret dir/极限.txt 失败 sk-abcdefg123456 BODYMARK", now=time.monotonic())
    time.sleep(0.45)
    app.processEvents()
    dialog._copy()
    copied = QGuiApplication.clipboard().text()
    leaked = any(token in copied for token in ("极限", "sk-", "BODYMARK", "/Users", "secret"))
    check("copy is safe", (not leaked) and "处理失败" in copied, copied)
    summary = diagnostic_summary(ledger.view(), commit="abc", system="Darwin", now=time.monotonic())
    check("summary phrase", "极限" not in summary and "处理失败" in summary, summary)
    window.close()
    return window


def test_save_lock():
    root = tempfile.mkdtemp(prefix="wb_cfg_")
    calls = []
    seen = {}

    def slow(cfg, prefs, ids, baseline):
        calls.append(1)
        time.sleep(0.35)
        return cfg

    dialog = ClassificationConfigDialog(
        root, default_config(), preferences=[],
        preference_save_callback=lambda prefs: None,
        save_all_callback=slow, defer_save=True,
    )
    button = dialog.buttons.button(QDialogButtonBox.Save)

    def probe():
        seen["save_enabled"] = button.isEnabled()
        seen["task_enabled"] = dialog.btn_task_status.isEnabled()
        dialog._on_save()

    QTimer.singleShot(60, probe)
    button.click()
    check("save once", calls == [1], str(calls))
    check("save locked", seen.get("save_enabled") is False and seen.get("task_enabled") is True, str(seen))
    dialog.deleteLater()


def test_guide_keeps_key():
    host = MainWindow()
    dialog = AiSettingsDialog(AiSettings(api_key=""), host)
    dialog.key_edit.setText("keep-me")
    QTimer.singleShot(0, lambda: app.activeModalWidget().accept())
    dialog._open_guide()
    check("guide keeps key", dialog.key_edit.text() == "keep-me", dialog.key_edit.text())
    check("guide title", app.focusWidget() is not None or dialog.windowTitle() == "配置 AI 接口")
    dialog.deleteLater()
    host.close()


def test_workbench_flow():
    root = tempfile.mkdtemp(prefix="wb_space_")
    plan = sample_plan(root)
    window = MainWindow()
    window.path_edit.setText(root)
    window.current_plan = plan
    window._plan_valid = True
    window._populate_table(plan)
    calls = []

    def fake_chat(settings, messages, temperature=0, timeout=20):
        calls.append(json.loads(messages[0]["content"]))
        if calls and calls[-1].get("question", "").startswith("超时"):
            raise TimeoutError("timed out")
        return "只是解释，不要移动"

    assistant_dialog.chat_completion = fake_chat
    window._ai_settings = ready_settings()
    assistant = window.on_global_assistant()
    app.processEvents()
    check("open does not call model", calls == [])
    check("same window title", assistant.windowTitle() == "AI 文件工作台")
    check("space label", "当前空间：" in assistant.space_label.text(), assistant.space_label.text())
    check("cloud label", assistant.connection_label.text() == "连接：DeepSeek", assistant.connection_label.text())
    check("entries", window.btn_global_ai.text() == "AI 助手" and window.btn_ai_review_pending.text() == "让 AI 复核待定项")

    assistant.input.setText("卡了吗")
    assistant.send()
    app.processEvents()
    first = assistant._current_id
    check("status stays local", calls == [] and "没有为此联网" in assistant.transcript.toPlainText())
    assistant.new_task()
    assistant.input.setText("怎么撤销")
    assistant.send()
    second = assistant._current_id
    check("two tasks", first and second and first != second, f"{first} {second}")
    assistant.task_list.setCurrentRow(1)
    app.processEvents()
    check("old task does not resend", calls == [] and "没有重新发送" in assistant.status.text(), assistant.status.text())

    window._ai_settings = AiSettings()
    assistant.refresh_context()
    assistant.new_task()
    assistant.input.setText("找出与「极限」有关的资料")
    assistant.send()
    check(
        "offline search",
        calls == [] and "极限.txt" in assistant.transcript.toPlainText(),
        assistant.transcript.toPlainText(),
    )
    check("unindexed note", "没有打开索引" in assistant.transcript.toPlainText())
    assistant.input.setText("找出与「流水线冒险」有关的资料")
    assistant.send()
    body_text = assistant.transcript.toPlainText()
    check("preview body hit", "实验报告.txt" in body_text and "当前预览正文" in body_text, body_text)
    window._ai_settings = ready_settings()
    assistant.refresh_context()

    window.table.selectRow(0)
    app.processEvents()
    assistant.new_task()
    assistant.input.setText("这些归哪")
    assistant.send()
    app.processEvents()
    check("enter does not send", calls == [])
    window.table.selectRow(1)
    app.processEvents()
    assistant.confirm_send()
    app.processEvents()
    check("selection change blocks send", calls == [], assistant.status.text())

    window.table.selectRow(0)
    app.processEvents()
    assistant.input.setText("这些归哪")
    assistant.send()
    assistant.confirm_send()
    check("confirmed once", wait_until(lambda: len(calls) == 1), str(calls))
    sent_name = calls[0]["files"][0]["name"] if calls and calls[0].get("files") else ""
    check("sent selected file", sent_name == plan.items[0].file.filename and "sk-" not in json.dumps(calls), sent_name)
    assistant.confirm_send()
    app.processEvents()
    check("second confirm does not resend", len(calls) == 1, str(len(calls)))

    assistant.new_task()
    assistant.input.setText("超时一下")
    assistant.send()
    assistant.confirm_send()
    check("timeout is failure", wait_until(lambda: "失败" in assistant.status.text()), assistant.status.text())
    check("timeout not waiting", "正在等待模型" not in assistant.status.text())

    window.table.selectRow(0)
    assistant.new_task()
    assistant.input.setText("给当前文件生成整理草案，证据不足先留在原位")
    assistant.send()
    version = assistant._draft_version
    old_snap = assistant._draft_snap
    assistant.input.setText("这些课件为什么放一起")
    assistant.send()
    check("follow-up stays local", len(calls) == 2, str(len(calls)))
    assistant.input.setText("只把实验报告放进作业")
    assistant.send()
    check("new draft version", assistant._draft_version != version)
    check(
        "old draft cannot be reused",
        old_snap is not None and not same_scope(assistant._capture(old_snap.question), old_snap),
    )

    window.table.selectRow(0)
    assistant.new_task()
    combo_row = plan.items[0]
    combo_row.semester = "2026秋"
    assistant.input.setText("给当前文件生成整理草案，证据不足先留在原位")
    assistant.send()
    assistant.draft_table.cellWidget(0, 2).setCurrentText("课程")
    assistant.draft_table.cellWidget(0, 3).setText("实验")
    assistant.draft_table.cellWidget(0, 5).setChecked(True)
    before_binding = {
        "space_id": assistant._draft_snap.space_id,
        "plan_seq": assistant._draft_snap.plan_seq,
        "plan_revision": assistant._draft_snap.plan_revision,
        "config_version": assistant._draft_snap.config_version,
        "connection_id": assistant._draft_snap.connection_id,
        "files": [{
            "file_id": item.file_id, "rel_path": item.rel_path, "size": item.size,
            "mtime_ns": item.mtime_ns, "space_id": item.space_id,
        } for item in assistant._draft_snap.files],
    }
    assistant._adopt()
    adopted = "已把 1 条" in assistant.status.text()
    check("adopt into preview", adopted, assistant.status.text())
    if adopted:
        target = window.current_plan.items[0].target_rel_path
        check("preview target changed", "实验" in target, target)
        again = window.assistant_adopt(
            [{"file_id": combo_row.file.rel_path, "direction": "课程", "semester": "2026秋",
              "category": "作业", "inner_path": "", "reason": "旧草案"}],
            before_binding,
        )
        check("old binding rejected", "不能采纳" in again or "已经变了" in again, again)
        other = dict(before_binding)
        other["space_id"] = "other-space"
        other["plan_revision"] = window.assistant_binding()["plan_revision"]
        other["config_version"] = window.assistant_binding()["config_version"]
        moved = window.assistant_adopt(
            [{"file_id": combo_row.file.rel_path, "direction": "课程", "semester": "2026秋",
              "category": "作业", "inner_path": "", "reason": "跨空间"}],
            other,
        )
        check("other space rejected", "不能采纳" in moved or "另一个" in moved or "已经变了" in moved, moved)

        src = os.path.join(root, combo_row.file.rel_path)
        digest = sha256_file(src)
        window.current_plan.items[0].selected = True
        storage = Storage(root)
        window._storage = storage
        result = execute_plan(window.current_plan, storage)
        moved_path = os.path.join(root, window.current_plan.items[0].target_rel_path)
        check(
            "execute moved",
            result.moved >= 1 and os.path.isfile(moved_path) and sha256_file(moved_path) == digest,
            result.summary() if hasattr(result, "summary") else str(result.errors),
        )
        undone = undo_latest_batch(storage)
        restored = os.path.isfile(src) and sha256_file(src) == digest
        check("undo restores hash", restored and not undone.errors_list, str(undone.errors_list))
        missing = undo_latest_batch(storage)
        check(
            "undo failure says next step",
            (not missing.is_complete) and bool(missing.errors_list),
            str(missing.errors_list),
        )
        storage.close()

    raw = open(assistant.store.path, encoding="utf-8").read()
    check("record has no key", "sk-" not in raw, raw[:240])
    check("record has no excerpt", "流水线冒险" not in raw and "实验要求甲" not in raw)
    window.close()


def test_model_review_to_preview():
    root = tempfile.mkdtemp(prefix="wb_review_")
    plan = sample_plan(root)
    window = MainWindow()
    window.path_edit.setText(root)
    window.current_plan, window._plan_valid = plan, True
    window._populate_table(plan)
    window._ai_settings = ready_settings()
    assistant = window.on_global_assistant()
    first = plan.items[0]
    target = first.target_rel_path
    source = os.path.join(root, first.file.rel_path)
    before = sha256_file(source)
    calls = []
    suggestion = {"file_id": "1", "direction": "课程", "category": "数学", "reason": "虚构示例"}

    def fake(settings, messages, **kwargs):
        calls.append(json.loads(messages[-1]["content"]))
        return json.dumps([suggestion])

    assistant_dialog.chat_completion = fake
    window.table.selectRow(0)
    assistant.start_example("复核待定项")
    snap = assistant._snapshot
    check("local draft before consent", not calls and assistant.draft_table.accessibleName() == "本地草案")
    for invalid in ([dict(suggestion, file_id="2")], [dict(suggestion, category="../外部")],
                    [dict(suggestion, category="NUL")], [dict(suggestion, inner_path="其他")],
                    [dict(suggestion, action="move")], [dict(suggestion, category=["错"])],
                    [suggestion, suggestion], {"suggestions": [suggestion], "other": 1}):
        try:
            model_draft(json.dumps(invalid), snap)
        except ValueError:
            continue
        check("bad model output refused", False)
    assistant.confirm_send()
    check("one confirmed review", wait_until(lambda: not assistant._waiting) and len(calls) == 1)
    check("numbered file only, no body", calls and calls[0]["files"][0]["file_id"] == "1"
          and "excerpt" not in calls[0]["files"][0] and root not in str(calls))
    check("model draft visible and unchecked", assistant.draft_table.accessibleName() == "模型建议"
          and not assistant.draft_table.cellWidget(0, 5).isChecked(), assistant.status.text())
    assistant._adopt()
    check("unchecked review leaves preview", first.target_rel_path == target)
    assistant.draft_table.cellWidget(0, 5).setChecked(True)
    assistant._adopt()
    check("missing semester can be corrected", assistant.btn_adopt.isEnabled() and first.target_rel_path == target)
    assistant.draft_table.cellWidget(0, 6).setText("2026秋")
    assistant.draft_table.cellWidget(0, 3).setText("微积分")
    assistant._adopt()
    check("review edited and adopted", "微积分" in first.target_rel_path and not assistant.btn_confirm.isEnabled(),
          assistant.status.text())
    check("adopt is preview only", os.path.isfile(source) and sha256_file(source) == before)
    window.table.selectRow(0)
    assistant.start_example("这些归哪")
    assistant.confirm_send()
    assistant.draft_table.cellWidget(0, 3).setText("自己填写")
    check("preserve manual edits", wait_until(lambda: not assistant._waiting)
          and assistant.draft_table.cellWidget(0, 3).text() == "自己填写")
    assistant.start_example("这些归哪")
    assistant.confirm_send()
    assistant._withdraw()
    check("withdraw ignores late reply", wait_until(lambda: not window._assistant_jobs.running_workers())
          and not assistant._draft_rows and assistant._snapshot is None)
    assistant.start_example("这些归哪")
    assistant.confirm_send()
    window.table.selectRow(1)
    check("changed selection ignores reply", wait_until(lambda: not assistant._waiting)
          and assistant.draft_table.accessibleName() == "本地草案")
    window.close()


def test_excerpts_do_not_escape():
    root = tempfile.mkdtemp(prefix="wb_read_")
    os.makedirs(root, exist_ok=True)
    with open(os.path.join(root, "note.txt"), "w", encoding="utf-8") as handle:
        handle.write("只有这段")
    with open(os.path.join(root, "slide.pdf"), "wb") as handle:
        handle.write(b"%PDF")
    window = MainWindow()
    window.path_edit.setText(root)
    notes = window.assistant_excerpts([
        {"file_id": "note.txt", "rel_path": "note.txt", "name": "note.txt"},
        {"file_id": "slide.pdf", "rel_path": "slide.pdf", "name": "slide.pdf"},
        {"file_id": "../note.txt", "rel_path": "../note.txt", "name": "note.txt"},
    ])
    by_id = {item["file_id"]: item for item in notes}
    check("text excerpt", by_id["note.txt"]["excerpt"].startswith("只有这段"))
    check("pdf unexplained", by_id["slide.pdf"]["status"] == "无法解析正文", by_id["slide.pdf"]["status"])
    check("parent refused", by_id["../note.txt"]["status"] == "拒绝读取")
    window.close()


def lifecycle() -> int:
    root = tempfile.mkdtemp(prefix="wb_life_")
    os.makedirs(root, exist_ok=True)
    window = MainWindow()
    window.path_edit.setText(root)
    window._ai_settings = ready_settings()

    def slow(settings, messages, temperature=0, timeout=20):
        time.sleep(0.7)
        return "晚到的回复"

    assistant_dialog.chat_completion = slow
    assistant = window.on_global_assistant()
    assistant.input.setText("你好")
    assistant.send()
    assistant.confirm_send()
    worker = assistant._worker
    if worker is None or not worker.isRunning():
        print("worker did not start")
        return 1
    assistant.close()
    end = time.time() + 4
    jobs = window._assistant_jobs
    while jobs.running_workers() and time.time() < end:
        app.processEvents()
        time.sleep(0.02)
    app.processEvents()
    if jobs.running_workers():
        print("worker still running")
        return 1
    if "晚到的回复" in assistant.transcript.toPlainText():
        print("late reply was shown")
        return 1
    print("LIFECYCLE_OK")
    return 0


def test_template_record_strips_files_and_secrets():
    saved = public_template({
        "title": "整理",
        "request": "归到课程 sk-abcdefg123456",
        "kind": "space",
        "scope_space_id": "space-a",
        "scope_label": "课程",
        "refs": [{"name": "过期文件.txt", "rel_path": "过期文件.txt"}],
        "excerpt": "流水线冒险",
    })
    packed = json.dumps(saved, ensure_ascii=False)
    check("template strips secret", "sk-" not in packed, packed)
    check("template strips files", "refs" not in saved and "过期文件" not in packed and "流水线冒险" not in packed)
    summary = usage_summary([
        {"state": "succeeded", "manual_edits": 2, "recovery": "", "steps": [{"elapsed_ms": 40}]},
        {"state": "failed", "manual_edits": 1, "recovery": "撤销已把文件放回原处", "steps": [{"elapsed_ms": 10}]},
    ])
    check(
        "usage counts",
        summary["finished"] == 2 and summary["succeeded"] == 1
        and summary["manual_edits"] == 3 and summary["duration_ms"] == 50
        and summary["recovery"] == "撤销已把文件放回原处",
        str(summary),
    )
    check("usage text", "成功 1 次" in usage_text(summary) and "人工改动 3 处" in usage_text(summary))


def test_templates_use_current_files():
    root = tempfile.mkdtemp(prefix="wb_tpl_")
    plan = sample_plan(root)
    window = MainWindow()
    window.path_edit.setText(root)
    window.current_plan = plan
    window._plan_valid = True
    window._populate_table(plan)
    calls = []
    assistant_dialog.chat_completion = lambda *args, **kwargs: calls.append(args) or "不要移动"
    window._ai_settings = ready_settings()
    assistant = window.on_global_assistant()
    app.processEvents()
    assistant.tasks.clear()
    assistant.templates.clear()
    assistant._current_id = ""
    assistant._persist()
    assistant.new_task()
    buttons = [button.text() for button in assistant.task_panel.findChildren(type(assistant.btn_save_template))]
    check("builtin course", "按课程整理新增文件" in buttons, str(buttons))
    check("builtin pending", "复核待定项" in buttons, str(buttons))

    assistant.input.setText("怎么撤销")
    assistant.send()
    assistant.save_current_template()
    check("help is not a template", "先不保存" in assistant.status.text(), assistant.status.text())

    assistant.new_task()
    assistant.input.setText("找出与「极限」有关的资料")
    assistant.send()
    assistant.new_task()
    assistant.input.setText("找出与「极限」有关的资料")
    assistant.send()
    check("repeat noticed", "出现了 2 次" in assistant.usage_label.text(), assistant.usage_label.text())
    assistant.save_top_repeat()
    check("saved repeat", "已存成常用任务" in assistant.status.text(), assistant.status.text())
    assistant.save_current_template()
    check("no duplicate template", "已经有同样" in assistant.status.text(), assistant.status.text())
    stored = json.loads(open(assistant.store.path, encoding="utf-8").read())
    template = stored["templates"][0]
    check("saved scope only", template["kind"] == "search" and "refs" not in template, str(template))
    check("saved text only", "过期文件" not in json.dumps(template, ensure_ascii=False))

    template_run = dict(assistant.templates[0])
    template_run["scope_space_id"] = "other-space"
    template_run["scope_label"] = "旧空间"
    template_run["refs"] = [{"name": "过期文件.txt", "rel_path": "过期文件.txt"}]
    before_calls = len(calls)
    assistant.run_template(template_run)
    app.processEvents()
    text = assistant.transcript.toPlainText()
    chips = " ".join(
        assistant.chip_row.itemAt(index).widget().text()
        for index in range(assistant.chip_row.count())
        if assistant.chip_row.itemAt(index).widget() is not None
    )
    check("space mismatch", "当前空间和保存时不同" in text and "没有沿用" in text, text)
    check("stale file absent", "过期文件" not in text and "过期文件" not in chips, text + chips)
    check("rerun does not send", len(calls) == before_calls, str(calls))

    assistant.run_template(BUILTIN_TEMPLATES[1])
    app.processEvents()
    pending = window.assistant_pending_files()
    names = {item.get("name") for item in assistant._refs}
    check(
        "review uses current pending",
        len(assistant._refs) == len(pending) and names == {item.get("name") for item in pending},
        str(names),
    )
    check("review stays local", len(calls) == before_calls, str(len(calls)))

    assistant.run_template(BUILTIN_TEMPLATES[0])
    app.processEvents()
    scope_text = assistant.transcript.toPlainText()
    check(
        "course lists current files",
        "这次范围" in scope_text and "实验报告.txt" in scope_text and "极限.txt" in scope_text,
        scope_text,
    )
    check("course does not send", len(calls) == before_calls)
    assistant.draft_table.cellWidget(0, 2).setCurrentText("课程")
    assistant.draft_table.cellWidget(0, 3).setText("实验")
    assistant.draft_table.cellWidget(0, 5).setChecked(True)
    assistant._remember_edits(assistant._count_draft_edits())
    assistant.note_recovery("撤销已把文件放回原处")
    check("manual edits recorded", int(assistant._current()["manual_edits"]) == 3, str(assistant._current()))
    check(
        "usage shows edits and recovery",
        "人工改动 3 处" in assistant.usage_label.text() and "撤销已把文件放回原处" in assistant.usage_label.text(),
        assistant.usage_label.text(),
    )
    window.close()


def test_close_does_not_abort():
    env = os.environ.copy()
    env["QT_QPA_PLATFORM"] = "offscreen"
    # 子进程按 UTF-8 输出，父进程也按 UTF-8 解码；Windows 默认 GBK 控制台会解码失败。
    env["PYTHONIOENCODING"] = "utf-8"
    env["PYTHONUTF8"] = "1"
    proc = subprocess.run(
        [sys.executable, os.path.abspath(__file__), "--lifecycle"],
        env=env, capture_output=True, text=True, timeout=30, cwd=SRC,
        encoding="utf-8", errors="replace",
    )
    output = proc.stdout + "\n" + proc.stderr
    check(
        "close keeps process alive",
        proc.returncode == 0 and "LIFECYCLE_OK" in proc.stdout and "Destroyed while thread" not in output,
        f"code={proc.returncode}\n{output[-800:]}",
    )


def main():
    test_intents_and_lookup()
    test_snapshot_rejects_escape_and_secret()
    test_status_panel_follows_and_diagnostic_is_safe()
    test_save_lock()
    test_guide_keeps_key()
    test_excerpts_do_not_escape()
    test_workbench_flow()
    test_model_review_to_preview()
    test_template_record_strips_files_and_secrets()
    test_templates_use_current_files()
    test_close_does_not_abort()
    print(f"{len(FAILURES)} failed" if FAILURES else "all passed")
    return 1 if FAILURES else 0


if __name__ == "__main__":
    if "--lifecycle" in sys.argv:
        raise SystemExit(lifecycle())
    raise SystemExit(main())


# ---- 接入 unittest：把本文件当黑盒脚本执行，退出码即结论（见 tests/_legacy_case.py）----
try:
    from ._legacy_case import LegacyScriptCase as _LegacyScriptCase
except ImportError:  # 直接执行本文件时没有包上下文
    from _legacy_case import LegacyScriptCase as _LegacyScriptCase


class ScriptTests(_LegacyScriptCase):
    script = __file__
