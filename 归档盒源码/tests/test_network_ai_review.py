"""联网 AI 审查：密钥不串厂商、回包不串线、首卡和发送同意分开。"""
from __future__ import annotations

import hashlib
import io
import json
import os
import shutil
import socket
import sys
import tempfile
import threading
import unittest
import urllib.error
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

SRC = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, SRC)

from PySide6.QtWidgets import QApplication, QMessageBox, QWidget  # noqa: E402

APP = QApplication.instance() or QApplication([])

import onboarding_guide  # noqa: E402
import product_prefs  # noqa: E402
import ai_fallback  # noqa: E402
from ai_fallback import (  # noqa: E402
    DEEPSEEK_BASE, DEEPSEEK_MODEL, AiSettings, AiStop, _http_failure,
    _request_body, get_provider, is_official_base, load_settings,
    ollama_agent_prompt, probe_settings, save_settings, upgrade_retired_preset,
)
from ai_settings_dialog import AiSettingsDialog  # noqa: E402
from executor import execute_plan, undo_latest_batch  # noqa: E402
from planner import MODE_BY_TYPE, generate_plan  # noqa: E402
from scanner import scan_directory  # noqa: E402
from storage import Storage  # noqa: E402


class _TempAppDir(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self._old = os.environ.get("ARCHIVEBOX_APP_DIR")
        os.environ["ARCHIVEBOX_APP_DIR"] = self._tmp.name

    def tearDown(self):
        if self._old is None:
            os.environ.pop("ARCHIVEBOX_APP_DIR", None)
        else:
            os.environ["ARCHIVEBOX_APP_DIR"] = self._old
        self._tmp.cleanup()


def _dialog(settings=None) -> AiSettingsDialog:
    dialog = AiSettingsDialog(settings or AiSettings())
    return dialog


class ProbeIsolationTests(_TempAppDir):
    def test_switching_vendor_does_not_keep_the_previous_key(self):
        dialog = _dialog()
        self.addCleanup(dialog.reject)
        dialog.key_edit.setText("sk-deepseek-example")
        dialog.provider_combo.setCurrentIndex(dialog.provider_combo.findData("moonshot"))
        draft = dialog._draft()
        self.assertEqual(draft.provider_id, "moonshot")
        self.assertEqual(draft.base_url, "https://api.moonshot.cn/v1")
        self.assertEqual(draft.model, "kimi-k3.1-pro")
        self.assertEqual(draft.api_key, "")
        self.assertEqual(dialog.key_edit.text(), "")
        dialog.provider_combo.setCurrentIndex(dialog.provider_combo.findData("deepseek"))
        self.assertEqual(dialog.key_edit.text(), "sk-deepseek-example")
        self.assertEqual(dialog._draft().provider_id, "deepseek")

    def test_stale_success_and_empty_reply_cannot_save(self):
        dialog = _dialog()
        self.addCleanup(dialog.reject)
        dialog.show()
        APP.processEvents()
        dialog.key_edit.setText("sk-deepseek-example")
        dialog._probe_token += 1
        old_token = dialog._probe_token
        old_stamp = dialog._stamp()
        dialog.provider_combo.setCurrentIndex(dialog.provider_combo.findData("moonshot"))
        dialog.key_edit.setText("sk-kimi-example")
        dialog._on_probe_done(old_token, old_stamp, True, "好")
        self.assertIsNone(dialog._accepted)
        self.assertTrue(dialog._btn_save.isHidden())
        self.assertNotIn("密钥可用", dialog.status.text())
        dialog._probe_token += 1
        empty_stamp = dialog._stamp()
        dialog._on_probe_done(dialog._probe_token, empty_stamp, True, "   ")
        self.assertIsNone(dialog._accepted)
        self.assertTrue(dialog._btn_save.isHidden())
        self.assertIn("没有有效内容", dialog.status.text())
        self.assertEqual(dialog.key_edit.text(), "sk-kimi-example")
        dialog._probe_token += 1
        good = dialog._stamp()
        dialog._on_probe_done(dialog._probe_token, good, True, "好")
        self.assertEqual(dialog._accepted, good)
        self.assertFalse(dialog._btn_save.isHidden())
        dialog.key_edit.setText("sk-kimi-changed")
        self.assertIsNone(dialog._accepted)
        self.assertTrue(dialog._btn_save.isHidden())

    def test_ollama_error_clears_when_returning_to_deepseek(self):
        dialog = _dialog(AiSettings(provider_id="ollama", model="llama3.2",
                                     base_url="http://127.0.0.1:11434/v1"))
        self.addCleanup(dialog.reject)
        dialog.show()
        APP.processEvents()
        dialog.status.setText("本机的 Ollama 服务还没启动。有基础就先启动它。")
        dialog.provider_combo.setCurrentIndex(dialog.provider_combo.findData("deepseek"))
        self.assertEqual(dialog.status.text(), "")
        self.assertEqual(dialog._selected_id(), "deepseek")
        self.assertEqual(dialog.key_edit.text(), "")
        self.assertEqual(dialog.link_btn.text(), "去 DeepSeek 官网创建密钥")
        self.assertIn("一串字符", dialog.key_help.text())
        self.assertIn("可能计费", dialog.key_help.text())

    def test_probe_requests_carry_only_the_selected_key(self):
        server = ThreadingHTTPServer(("127.0.0.1", 0), _ProbeHandler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(server.shutdown)
        base = f"http://127.0.0.1:{server.server_address[1]}/v1"
        seen = []
        original = ai_fallback._open_request

        def capture(request, timeout=20):
            seen.append(request.get_header("Authorization") or "")
            return original(request, timeout=timeout)

        ai_fallback._open_request = capture
        self.addCleanup(
            lambda: setattr(ai_fallback, "_open_request", original))
        deepseek = AiSettings(
            provider_id="deepseek", base_url=base,
            model="deepseek-flash", api_key="sk-deepseek-example")
        kimi = AiSettings(
            provider_id="moonshot", base_url=base,
            model="kimi-k3.1-pro", api_key="sk-kimi-example")
        self.assertEqual(probe_settings(deepseek, timeout=3), "好")
        self.assertEqual(probe_settings(kimi, timeout=3), "好")
        self.assertEqual(seen[0], "Bearer sk-deepseek-example")
        self.assertEqual(seen[1], "Bearer sk-kimi-example")
        dialog = _dialog()
        self.addCleanup(dialog.reject)
        dialog.key_edit.setText("sk-deepseek-example")
        dialog.provider_combo.setCurrentIndex(dialog.provider_combo.findData("moonshot"))
        dialog.key_edit.setText("sk-kimi-example")
        draft = dialog._draft()
        self.assertEqual(draft.api_key, "sk-kimi-example")
        self.assertNotIn("sk-deepseek-example", draft.api_key)

    def test_plain_sk_stays_on_the_current_vendor(self):
        dialog = _dialog()
        self.addCleanup(dialog.reject)
        dialog.provider_combo.setCurrentIndex(dialog.provider_combo.findData("moonshot"))
        dialog.paste_edit.setPlainText("sk-plain-not-a-vendor-prefix")
        dialog._on_detect()
        self.assertEqual(dialog._selected_id(), "moonshot")
        self.assertIn("当前选择", dialog.status.text())
        self.assertIn("sk-plain-not-a-vendor-prefix", dialog.key_edit.text())

    def test_curl_for_another_vendor_waits_for_confirmation(self):
        dialog = _dialog()
        self.addCleanup(dialog.reject)
        dialog.paste_edit.setPlainText(
            'curl https://api.openai.com/v1/chat/completions '
            '-H "Authorization: Bearer sk-openai-example"'
        )
        answers = iter([QMessageBox.StandardButton.No, QMessageBox.StandardButton.Yes])
        original = QMessageBox.question
        QMessageBox.question = lambda *args, **kwargs: next(answers)
        try:
            dialog._on_detect()
            self.assertEqual(dialog._selected_id(), "deepseek")
            self.assertIn("没有切换", dialog.status.text())
            dialog._on_detect()
        finally:
            QMessageBox.question = original
        self.assertEqual(dialog._selected_id(), "openai")
        self.assertEqual(dialog._draft().base_url, "https://api.openai.com/v1")
        self.assertEqual(dialog.key_edit.text(), "sk-openai-example")


class ModelPresetTests(_TempAppDir):
    def test_current_presets_and_legacy_defaults(self):
        self.assertEqual(DEEPSEEK_MODEL, "deepseek-flash")
        self.assertEqual(get_provider("moonshot").model, "kimi-k3.1-pro")
        self.assertEqual(get_provider("groq").model, "openai/gpt-oss-20b")
        self.assertEqual(get_provider("siliconflow").model, "deepseek-ai/DeepSeek-V4-Flash")
        self.assertIn("platform.deepseek.com/api_keys", get_provider("deepseek").key_page_url)
        self.assertIn("platform.deepseek.com/top_up", get_provider("deepseek").top_up_url)
        self.assertIn("api.moonshot.cn", get_provider("moonshot").base_url)
        self.assertIn("platform.kimi.com", get_provider("moonshot").key_page_url)
        upgraded = upgrade_retired_preset("deepseek", DEEPSEEK_BASE, "deepseek-chat")
        self.assertEqual(upgraded, "deepseek-flash")
        kept = upgrade_retired_preset(
            "deepseek", "https://proxy.example/v1", "deepseek-chat")
        self.assertEqual(kept, "deepseek-chat")
        custom = upgrade_retired_preset("deepseek", DEEPSEEK_BASE, "my-private-model")
        self.assertEqual(custom, "my-private-model")
        path = os.path.join(self._tmp.name, "ai.json")
        with open(path, "w", encoding="utf-8") as handle:
            json.dump({
                "provider_id": "deepseek",
                "base_url": DEEPSEEK_BASE,
                "model": "deepseek-chat",
                "api_key": "sk-legacy",
                "enabled": True,
            }, handle)
        loaded = load_settings()
        self.assertEqual(loaded.model, "deepseek-flash")
        self.assertEqual(loaded.api_key, "sk-legacy")
        self.assertFalse(loaded.enabled is None)

    def test_probe_body_is_the_fixed_sentence(self):
        deepseek = AiSettings(
            provider_id="deepseek", base_url=DEEPSEEK_BASE,
            model="deepseek-flash", api_key="sk-example")
        body = _request_body(
            deepseek, [{"role": "user", "content": "回复一个字：好"}], 0)
        self.assertEqual(body["messages"][0]["content"], "回复一个字：好")
        self.assertEqual(body["thinking"], {"type": "disabled"})
        kimi = AiSettings(
            provider_id="moonshot", base_url="https://api.moonshot.cn/v1",
            model="kimi-k3.1-pro", api_key="sk-example")
        kimi_body = _request_body(
            kimi, [{"role": "user", "content": "回复一个字：好"}], 0)
        self.assertNotIn("temperature", kimi_body)
        self.assertEqual(kimi_body["reasoning_effort"], "low")

    def test_failures_stay_distinct(self):
        cloud = AiSettings(
            provider_id="deepseek", base_url=DEEPSEEK_BASE,
            model="deepseek-flash", api_key="sk-example")
        auth = _http_failure(cloud, urllib.error.HTTPError(
            "https://api.deepseek.com/v1/chat/completions", 401, "no",
            hdrs=None, fp=io.BytesIO(b'{"error":"invalid api key"}')))
        self.assertEqual(auth.kind, "auth")
        self.assertIn("密钥", str(auth))
        balance = _http_failure(cloud, urllib.error.HTTPError(
            "https://api.deepseek.com/v1/chat/completions", 402, "pay",
            hdrs=None, fp=io.BytesIO(b'{"error":"Insufficient Balance"}')))
        self.assertEqual(balance.kind, "balance")
        self.assertIn("platform.deepseek.com/top_up", str(balance))
        limited = _http_failure(cloud, urllib.error.HTTPError(
            "https://api.deepseek.com/v1/chat/completions", 429, "slow",
            hdrs=None, fp=io.BytesIO(b'{"error":"rate limit"}')))
        self.assertEqual(limited.kind, "rate")
        missing = _http_failure(cloud, urllib.error.HTTPError(
            "https://api.deepseek.com/v1/chat/completions", 404, "no",
            hdrs=None, fp=io.BytesIO(b'{"error":"model does not exist"}')))
        self.assertEqual(missing.kind, "model")


class _ProbeHandler(BaseHTTPRequestHandler):
    def do_POST(self):  # noqa: N802
        length = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(length)
        try:
            model = json.loads(raw.decode("utf-8")).get("model")
        except json.JSONDecodeError:
            model = ""
        if model == "missing-model":
            payload = {"error": {"message": "model 'missing-model' not found"}}
            status = 404
        elif model == "blank-model":
            payload = {"choices": [{"message": {"content": "   "}}]}
            status = 200
        else:
            payload = {"choices": [{"message": {"content": "好"}}]}
            status = 200
        data = json.dumps(payload).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, fmt, *args):
        return


class OllamaProbeTests(_TempAppDir):
    def test_down_missing_and_success_are_distinct(self):
        held = socket.socket()
        held.bind(("127.0.0.1", 0))
        closed_port = held.getsockname()[1]
        held.close()
        down = AiSettings(
            provider_id="ollama",
            base_url=f"http://127.0.0.1:{closed_port}/v1",
            model="llama3.2",
        )
        with self.assertRaises(AiStop) as caught:
            probe_settings(down, timeout=2)
        self.assertEqual(caught.exception.kind, "ollama_down")
        self.assertIn("还没启动", str(caught.exception))

        server = ThreadingHTTPServer(("127.0.0.1", 0), _ProbeHandler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(server.shutdown)
        base = f"http://127.0.0.1:{server.server_address[1]}/v1"
        missing = AiSettings(provider_id="ollama", base_url=base, model="missing-model")
        with self.assertRaises(AiStop) as missing_caught:
            probe_settings(missing, timeout=3)
        self.assertEqual(missing_caught.exception.kind, "ollama_model")
        blank = AiSettings(provider_id="ollama", base_url=base, model="blank-model")
        with self.assertRaises(AiStop) as blank_caught:
            probe_settings(blank, timeout=3)
        self.assertEqual(blank_caught.exception.kind, "empty")
        ready = AiSettings(provider_id="ollama", base_url=base, model="llama3.2")
        self.assertEqual(probe_settings(ready, timeout=3), "好")

    def test_agent_prompt_names_this_computer_and_the_exact_model(self):
        mac = ollama_agent_prompt("qwen2.5:3b", "Darwin")
        self.assertIn("这台 Mac", mac)
        self.assertIn("qwen2.5:3b", mac)
        self.assertIn("实际生成", mac)
        windows = ollama_agent_prompt("llama3.2", "Windows")
        self.assertIn("Windows", windows)
        self.assertNotIn("这台 Mac", windows)

    def test_save_ollama_survives_reload(self):
        dialog = _dialog(AiSettings(provider_id="ollama", model="llama3.2",
                                     base_url="http://127.0.0.1:11434/v1"))
        self.addCleanup(dialog.reject)
        dialog.model_pick.setCurrentText("qwen2.5:3b")
        dialog._accepted = dialog._stamp()
        dialog._on_save()
        loaded = load_settings()
        self.assertEqual(loaded.provider_id, "ollama")
        self.assertEqual(loaded.model, "qwen2.5:3b")
        self.assertTrue(loaded.ready())
        self.assertFalse(loaded.enabled)
        self.assertIn("本地模型已就绪", loaded.status_text())
        self.assertIn("qwen2.5:3b", loaded.status_text())
        again = _dialog(loaded)
        self.addCleanup(again.reject)
        self.assertEqual(again.provider_combo.currentData(), "ollama")
        self.assertEqual(again.model_pick.currentText(), "qwen2.5:3b")
        self.assertFalse(again.btn_skip_ollama.isHidden())


class FirstCardTests(_TempAppDir):
    def _host(self):
        host = QWidget()
        host.resize(900, 640)
        host._guide_auto = False
        host.opened = []

        def cancel():
            host.opened.append("cancel")
            return False

        host.on_ai_settings = cancel
        host.show()
        APP.processEvents()
        self.addCleanup(host.close)
        return host

    def test_cancel_returns_save_marks_configured_and_organize_continues(self):
        host = self._host()
        card = onboarding_guide.NetworkAiCard(host)
        self.assertEqual(card._btn_configure.text(), "配置联网 AI")
        self.assertEqual(card._btn_organize.text(), "先去整理")
        self.assertFalse(hasattr(card, "_btn_skip"))
        card._configure()
        self.assertEqual(host.opened, ["cancel"])
        self.assertFalse(product_prefs.load_prefs().network_ai_card_dismissed)
        self.assertIn("现在也可以先整理", card._body.text())

        def accept():
            save_settings(AiSettings(
                provider_id="deepseek", base_url=DEEPSEEK_BASE,
                model="deepseek-flash", api_key="sk-example", enabled=False))
            return True

        host.on_ai_settings = accept
        card._configure()
        self.assertTrue(product_prefs.load_prefs().network_ai_card_dismissed)
        self.assertIn("已配置", card._body.text())
        self.assertIn("DeepSeek", card._body.text())
        self.assertFalse(card.finished)
        self.assertEqual(product_prefs.load_prefs().guide_seen, "")

        host2 = self._host()
        onboarding_guide.schedule_first_run_guide(host2, delay_ms=0)
        APP.processEvents()
        self.assertIsNone(getattr(host2, "_network_ai_card", None))
        guide = getattr(host2, "_first_run_guide", None)
        self.assertIsNotNone(guide)
        self.assertEqual(guide._step.title, "先选一个文件夹")

    def test_organize_now_dismisses_card_without_marking_guide_phases(self):
        product_prefs.set_network_ai_card_dismissed(False)
        host = self._host()
        card = onboarding_guide.NetworkAiCard(host)
        card._organize()
        self.assertTrue(card.finished)
        self.assertTrue(product_prefs.load_prefs().network_ai_card_dismissed)
        self.assertEqual(product_prefs.load_prefs().guide_seen, "")
        guide = host._first_run_guide
        self.assertEqual(guide._step.phase, "choose")


class LocalOrganizeTests(unittest.TestCase):
    def test_scan_preview_confirm_and_undo_without_ai(self):
        root = tempfile.mkdtemp(prefix="archivebox-noai-")
        self.addCleanup(shutil.rmtree, root, True)
        source = os.path.join(root, "笔记.txt")
        payload = "合成样本，不配 AI。\n"
        with open(source, "w", encoding="utf-8") as handle:
            handle.write(payload)
        scanned = scan_directory(root)
        self.assertEqual(scanned.errors, [])
        self.assertEqual([item.rel_path for item in scanned.files], ["笔记.txt"])
        plan = generate_plan(scanned, MODE_BY_TYPE, [])
        self.assertGreaterEqual(plan.total, 1)
        moved = [item for item in plan.items if item.selected and item.target_rel_path
                 and item.target_rel_path != item.file.rel_path]
        self.assertTrue(moved, "预览没有给出可执行的去向")
        self.assertTrue(os.path.isfile(source))
        self.assertFalse(os.path.isfile(os.path.join(root, moved[0].target_rel_path)))
        storage = Storage(root)
        self.addCleanup(storage.close)
        result = execute_plan(plan, storage)
        self.assertEqual(result.errors, [])
        self.assertFalse(os.path.isfile(source))
        target = os.path.join(root, moved[0].target_rel_path)
        self.assertTrue(os.path.isfile(target))
        with open(target, encoding="utf-8") as handle:
            self.assertEqual(handle.read(), payload)
        undo = undo_latest_batch(storage)
        self.assertGreaterEqual(undo.restored, 1)
        self.assertEqual(undo.errors_list, [])
        self.assertTrue(os.path.isfile(source))
        self.assertFalse(os.path.isfile(target))
        with open(source, encoding="utf-8") as handle:
            restored = handle.read()
        self.assertEqual(restored, payload)
        self.assertEqual(
            hashlib.sha256(restored.encode("utf-8")).hexdigest(),
            hashlib.sha256(payload.encode("utf-8")).hexdigest(),
        )


class MenuConsentTests(_TempAppDir):
    def test_settings_menu_opens_before_the_card_and_does_not_grant_consent(self):
        import main
        window = main.MainWindow()
        self.addCleanup(window.close)
        labels = []
        settings_action = None
        for top in window.menuBar().actions():
            menu = top.menu()
            if menu is None or menu.title() != "设置":
                continue
            for action in menu.actions():
                labels.append(action.text())
                if action.text() == "联网 AI…":
                    settings_action = action
        self.assertIn("联网 AI…", labels)
        opened = []

        def menu_open():
            opened.append(True)
            return False

        def save_as_if_the_dialog_checked_send():
            opened.append("saved")
            window._ai_settings = AiSettings(
                provider_id="deepseek", base_url=DEEPSEEK_BASE,
                model="deepseek-flash", api_key="sk-example", enabled=True)
            return True

        window.on_ai_settings = menu_open
        window._ai_settings = AiSettings()
        self.assertIsNotNone(settings_action)
        settings_action.triggered.disconnect()
        settings_action.triggered.connect(menu_open)
        settings_action.trigger()
        self.assertEqual(opened, [True])
        window.on_ai_settings = save_as_if_the_dialog_checked_send
        asked = []
        window._ask_ai_consent = lambda: asked.append(window._ai_consent_text()) or False
        window.ai_check.setChecked(True)
        APP.processEvents()
        self.assertEqual(opened, [True, "saved"])
        self.assertFalse(window._ai_consent_given)
        self.assertFalse(window.ai_check.isChecked())
        self.assertFalse(window._ai_settings.enabled)
        self.assertEqual(asked, [])
        window._ai_settings.api_key = "sk-example"
        window._ai_settings.model = "deepseek-flash"
        window._ai_settings.base_url = DEEPSEEK_BASE
        window._ask_ai_consent = lambda: asked.append(window._ai_consent_text()) or True
        window.ai_check.setChecked(True)
        APP.processEvents()
        self.assertEqual(len(asked), 1)
        self.assertIn("DeepSeek", asked[0])
        self.assertIn("文件名", asked[0])
        self.assertIn("不会上传整个文件", asked[0])
        self.assertTrue(window._ai_consent_given)
        self.assertEqual(window.btn_ai_review_pending.text(), "让 AI 帮我分类")
        self.assertIn("保持原位", window.pending_ai_hint.text())


def _pending_plan(root: str):
    from scanner import FileEntry
    from planner import MODE_BY_DIRECTION_SEMESTER, OrganizePlan, PlanItem
    entry = FileEntry(
        abs_path=os.path.join(root, "笔记.txt"),
        rel_path="笔记.txt",
        filename="笔记.txt",
        file_type="文档",
        size=12,
        size_display="12 B",
    )
    item = PlanItem(
        file=entry,
        course="",
        file_type="文档",
        rule_applied="未能归类",
        target_dir_rel="",
        target_filename="笔记.txt",
        target_rel_path="笔记.txt",
        direction="待定",
        rule_key="fallback",
        selected=False,
        content_text="合成正文：这是一份课堂笔记。",
    )
    return OrganizePlan(
        root=root, mode=MODE_BY_DIRECTION_SEMESTER, rules=[], items=[item])


class PendingAskTests(_TempAppDir):
    def test_file_requests_stay_zero_until_the_same_confirmation(self):
        import main
        from ai_fallback import allowed_pairs
        window = main.MainWindow()
        self.addCleanup(window.close)
        plan = _pending_plan(self._tmp.name)
        window.current_plan = plan
        window._plan_valid = True
        self.assertEqual(window._plan_row_status(plan.items[0]), "保持原位")
        calls = []
        direction, category = allowed_pairs(window.classification_config)[0]

        def transport(_settings, messages):
            user = messages[-1]["content"]
            calls.append(user)
            return json.dumps({
                "file": "笔记.txt",
                "direction": direction,
                "category": category,
                "action": "move",
                "evidence": "正文写明这是课堂笔记",
            }, ensure_ascii=False)

        window._ai_file_transport = transport
        window._ask_ai_consent = lambda: False
        window._ai_settings = AiSettings(
            provider_id="deepseek", base_url=DEEPSEEK_BASE,
            model="deepseek-flash", api_key="sk-example", enabled=False)
        window.on_classify_pending_with_ai()
        self.assertEqual(calls, [])
        self.assertEqual(plan.items[0].direction, "待定")
        self.assertFalse(window._ai_consent_given)
        self.assertIsNone(window._file_ai_for_plan(plan.mode))
        self.assertEqual(calls, [])

        window._ai_consent_given = False
        window.ai_check.blockSignals(True)
        window.ai_check.setChecked(True)
        window.ai_check.blockSignals(False)
        self.assertIsNone(window._file_ai_for_plan(plan.mode))
        window.ai_check.blockSignals(True)
        window.ai_check.setChecked(False)
        window.ai_check.blockSignals(False)

        window._ai_settings = AiSettings()
        configured = {"done": False}

        def open_settings(*, invalidate_plan):
            configured["done"] = True
            self.assertFalse(invalidate_plan)
            window._ai_settings = AiSettings(
                provider_id="deepseek", base_url=DEEPSEEK_BASE,
                model="deepseek-flash", api_key="sk-example", enabled=False)
            return True

        window._open_ai_settings = open_settings
        window.on_classify_pending_with_ai()
        self.assertTrue(configured["done"])
        self.assertEqual(calls, [])
        self.assertEqual(plan.items[0].direction, "待定")

        window._ask_ai_consent = lambda: True
        note = window.on_classify_pending_with_ai()
        self.assertEqual(len(calls), 1)
        self.assertIn("笔记.txt", calls[0])
        self.assertIn("合成正文", calls[0])
        self.assertNotIn("回复一个字：好", calls[0])
        self.assertEqual(plan.items[0].direction, direction)
        self.assertEqual(plan.items[0].category, category)
        self.assertIn("AI", plan.items[0].rule_applied)
        self.assertIn("课堂笔记", plan.items[0].rule_applied)
        self.assertTrue(window._ai_consent_given)


class SideDoorConsentTests(_TempAppDir):
    def test_consult_and_assistant_use_the_same_confirmation(self):
        import assistant_dialog
        import main
        from ai_consult_dialog import AiConsultDialog
        from ai_fallback import AiSettings

        window = main.MainWindow()
        self.addCleanup(window.close)
        window._ai_settings = AiSettings(
            provider_id="deepseek",
            base_url=DEEPSEEK_BASE,
            model="deepseek-flash",
            api_key="sk-example",
            enabled=False,
        )
        seen = []

        def refuse():
            seen.append(window._ai_consent_scene)
            return False

        window._ask_ai_consent = refuse
        root = tempfile.mkdtemp(prefix="side_door_")
        self.addCleanup(lambda: os.path.isdir(root) and shutil.rmtree(root, ignore_errors=True))
        dialog = AiConsultDialog(window, root)
        self.addCleanup(dialog.close)
        scans = []

        def fake_scan(*, then_analyze):
            scans.append(then_analyze)
            dialog._busy = False

        dialog._start_scan = fake_scan
        dialog.start_scan_and_analyze()
        self.assertEqual(scans, [False])
        self.assertEqual(seen, ["consult"])
        self.assertNotIn("consult", window._ai_consent_scenes)
        text = window._ai_consent_text("consult")
        self.assertIn("绝对路径", text)
        self.assertIn("文件名", text)
        self.assertIn("不会上传文件正文", text)

        dialog.snapshot = object()
        dialog.session = object()
        dialog.input_edit.setText("继续说说")
        dialog.send_message()
        self.assertEqual(dialog.input_edit.text(), "继续说说")
        self.assertIsNone(dialog._chat_worker)
        dialog.generate_preview_plan()
        self.assertIsNone(dialog._plan_worker)
        self.assertEqual(seen, ["consult", "consult", "consult"])

        window._ask_ai_consent = lambda: True
        dialog.start_scan_and_analyze()
        self.assertEqual(scans[-1], True)
        self.assertIn("consult", window._ai_consent_scenes)

        calls = []
        original = assistant_dialog.chat_completion

        def fake_chat(*args, **kwargs):
            calls.append(args)
            return "好"

        assistant_dialog.chat_completion = fake_chat
        self.addCleanup(lambda: setattr(assistant_dialog, "chat_completion", original))
        window._ask_ai_consent = refuse
        assistant = window.on_global_assistant()
        self.addCleanup(assistant.close)
        assistant.input.setText("你好")
        assistant.send()
        assistant.confirm_send()
        self.assertEqual(calls, [])
        self.assertIn("assistant", seen)
        self.assertIn("相对路径", window._ai_consent_text("assistant"))
        self.assertIn("不会上传文件正文", window._ai_consent_text("assistant"))
        window._ask_ai_consent = lambda: True
        assistant.confirm_send()
        self.assertTrue(assistant._worker.wait(2000))
        APP.processEvents()
        self.assertEqual(len(calls), 1)
        self.assertIn("assistant", window._ai_consent_scenes)


class PromptPairSelectionTests(unittest.TestCase):
    def test_pendulum_text_includes_college_physics_not_only_the_name_prefix(self):
        from ai_fallback import _MAX_PROMPT_PAIRS, _messages, _select_prompt_pairs, allowed_pairs

        class _File:
            filename = "合成样本-zzq.txt"
            rel_path = "合成样本-zzq.txt"
            file_type = "文档"

        class _Item:
            file = _File()
            content_text = "明天要交一份实验报告，题目是单摆周期测量。"
            ocr_text = ""

        pairs = allowed_pairs()
        self.assertGreater(len(pairs), _MAX_PROMPT_PAIRS)
        self.assertNotIn(("课程", "大学物理"), pairs[:_MAX_PROMPT_PAIRS])
        selected = _select_prompt_pairs(_Item(), pairs)
        self.assertIn(("课程", "大学物理"), selected)
        self.assertLessEqual(len(selected), _MAX_PROMPT_PAIRS)
        prompt = _messages(_Item(), pairs, False)[1]["content"]
        self.assertIn("课程/大学物理", prompt)
        self.assertIn("已按这份文件挑选", prompt)

    def test_unrelated_file_still_caps_the_list_and_reaches_later_names(self):
        from ai_fallback import _MAX_PROMPT_PAIRS, _select_prompt_pairs

        class _File:
            filename = "完全看不懂的资料.xyz"
            rel_path = "完全看不懂的资料.xyz"

        class _Item:
            file = _File()
            content_text = "x"
            ocr_text = ""

        pairs = [("课程", f"类别{index}") for index in range(300)]
        selected = _select_prompt_pairs(_Item(), pairs)
        indexes = [int(category.removeprefix("类别")) for _direction, category in selected]
        self.assertEqual(len(selected), _MAX_PROMPT_PAIRS)
        self.assertGreater(max(indexes), 200)
        self.assertNotEqual(indexes, list(range(_MAX_PROMPT_PAIRS)))


class _CapturedResponse:
    def __init__(self, payload: bytes):
        self._payload = payload

    def read(self):
        return self._payload

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False


def _capture_requests(test, records, started=None, release=None):
    original = ai_fallback._open_request

    def capture(request, timeout=20):
        body = request.data or b""
        records.append({
            "url": request.full_url,
            "auth": request.get_header("Authorization") or "",
            "body": json.loads(body.decode("utf-8")) if body else {},
        })
        if started is not None:
            started.set()
        if release is not None and not release.wait(5):
            raise TimeoutError("测试没有放行这次回包")
        payload = json.dumps(
            {"choices": [{"message": {"content": "好"}}]},
            ensure_ascii=False,
        ).encode("utf-8")
        return _CapturedResponse(payload)

    ai_fallback._open_request = capture
    test.addCleanup(lambda: setattr(ai_fallback, "_open_request", original))


def _wait_probe(dialog):
    probe = dialog._probe
    if probe is not None:
        probe.wait(5000)
    for _ in range(10):
        APP.processEvents()


class EndpointBundleTests(_TempAppDir):
    def test_custom_key_returns_with_its_own_address_and_model(self):
        dialog = _dialog()
        self.addCleanup(dialog.reject)
        dialog.provider_combo.setCurrentIndex(dialog.provider_combo.findData("custom"))
        dialog.base_url_edit.setText("http://127.0.0.1:9/v1")
        dialog.model_edit.setText("proxy-model")
        dialog.key_edit.setText("sk-custom-example")
        dialog.provider_combo.setCurrentIndex(dialog.provider_combo.findData("moonshot"))
        dialog.key_edit.setText("sk-kimi-example")
        kimi = dialog._draft()
        self.assertEqual(kimi.provider_id, "moonshot")
        self.assertEqual(kimi.base_url, "https://api.moonshot.cn/v1")
        self.assertEqual(kimi.model, "kimi-k3.1-pro")
        self.assertEqual(kimi.api_key, "sk-kimi-example")
        dialog.provider_combo.setCurrentIndex(dialog.provider_combo.findData("custom"))
        custom = dialog._draft()
        self.assertEqual(custom.provider_id, "custom")
        self.assertEqual(custom.base_url, "http://127.0.0.1:9/v1")
        self.assertEqual(custom.model, "proxy-model")
        self.assertEqual(custom.api_key, "sk-custom-example")
        self.assertNotIn("moonshot", custom.base_url)
        records = []
        _capture_requests(self, records)
        dialog._on_test()
        _wait_probe(dialog)
        self.assertEqual(len(records), 1)
        self.assertEqual(records[0]["url"], "http://127.0.0.1:9/v1/chat/completions")
        self.assertEqual(records[0]["auth"], "Bearer sk-custom-example")
        self.assertEqual(records[0]["body"]["model"], "proxy-model")
        self.assertNotIn("api.moonshot.cn", records[0]["url"])

    def test_old_proxy_stays_visible_until_the_user_migrates(self):
        path = os.path.join(self._tmp.name, "ai.json")
        with open(path, "w", encoding="utf-8") as handle:
            json.dump({
                "provider_id": "deepseek",
                "base_url": "https://proxy.example/v1",
                "model": "deepseek-chat",
                "api_key": "sk-proxy-example",
                "enabled": True,
            }, handle)
        loaded = load_settings()
        self.assertEqual(loaded.provider_id, "deepseek")
        self.assertEqual(loaded.base_url, "https://proxy.example/v1")
        self.assertEqual(loaded.model, "deepseek-chat")
        dialog = _dialog(loaded)
        self.addCleanup(dialog.reject)
        dialog.show()
        APP.processEvents()
        self.assertFalse(dialog.base_url_edit.isHidden())
        self.assertIn("proxy.example", dialog.base_url_edit.text())
        self.assertTrue(dialog.migrate_btn.isVisible())
        draft = dialog._draft()
        self.assertEqual(draft.base_url, "https://proxy.example/v1")
        self.assertEqual(draft.model, "deepseek-chat")
        self.assertEqual(draft.api_key, "sk-proxy-example")
        self.assertNotIn("api.deepseek.com", draft.base_url)
        records = []
        _capture_requests(self, records)
        dialog._on_test()
        _wait_probe(dialog)
        self.assertEqual(records[0]["url"], "https://proxy.example/v1/chat/completions")
        self.assertEqual(records[0]["auth"], "Bearer sk-proxy-example")
        self.assertEqual(records[0]["body"]["model"], "deepseek-chat")
        self.assertNotIn("api.deepseek.com", records[0]["url"])

        original = QMessageBox.question
        QMessageBox.question = lambda *args, **kwargs: QMessageBox.StandardButton.No
        try:
            dialog._confirm_migrate_custom()
        finally:
            QMessageBox.question = original
        self.assertEqual(dialog._selected_id(), "deepseek")
        self.assertEqual(dialog._draft().base_url, "https://proxy.example/v1")
        self.assertEqual(dialog._draft().api_key, "sk-proxy-example")

        QMessageBox.question = lambda *args, **kwargs: QMessageBox.StandardButton.Yes
        try:
            dialog._confirm_migrate_custom()
        finally:
            QMessageBox.question = original
        self.assertEqual(dialog._selected_id(), "custom")
        migrated = dialog._draft()
        self.assertEqual(migrated.base_url, "https://proxy.example/v1")
        self.assertEqual(migrated.model, "deepseek-chat")
        self.assertEqual(migrated.api_key, "sk-proxy-example")
        dialog._on_test()
        _wait_probe(dialog)
        self.assertEqual(records[-1]["url"], "https://proxy.example/v1/chat/completions")
        self.assertEqual(records[-1]["auth"], "Bearer sk-proxy-example")
        self.assertNotIn("api.deepseek.com", records[-1]["url"])

    def test_both_official_deepseek_addresses_upgrade_chat_to_flash(self):
        self.assertTrue(is_official_base("deepseek", DEEPSEEK_BASE))
        self.assertTrue(is_official_base("deepseek", "https://api.deepseek.com"))
        self.assertFalse(is_official_base("deepseek", "https://proxy.example/v1"))
        records = []
        _capture_requests(self, records)
        for base in (DEEPSEEK_BASE, "https://api.deepseek.com"):
            path = os.path.join(self._tmp.name, "ai.json")
            with open(path, "w", encoding="utf-8") as handle:
                json.dump({
                    "provider_id": "deepseek",
                    "base_url": base,
                    "model": "deepseek-chat",
                    "api_key": "sk-official-example",
                    "enabled": False,
                }, handle)
            loaded = load_settings()
            self.assertEqual(loaded.model, "deepseek-flash", base)
            self.assertEqual(upgrade_retired_preset("deepseek", base, "deepseek-chat"),
                             "deepseek-flash")
            dialog = _dialog(loaded)
            self.addCleanup(dialog.reject)
            dialog.show()
            APP.processEvents()
            self.assertTrue(dialog.base_url_edit.isHidden(), base)
            self.assertFalse(dialog.migrate_btn.isVisible())
            draft = dialog._draft()
            self.assertEqual(draft.base_url, base.rstrip("/"))
            self.assertEqual(draft.model, "deepseek-flash")
            self.assertEqual(draft.api_key, "sk-official-example")
            dialog._on_test()
            _wait_probe(dialog)
            seen = records[-1]
            self.assertEqual(seen["url"], base.rstrip("/") + "/chat/completions")
            self.assertEqual(seen["auth"], "Bearer sk-official-example")
            self.assertEqual(seen["body"]["model"], "deepseek-flash")
            self.assertNotIn("proxy.example", seen["url"])

    def test_late_reply_cannot_apply_after_vendor_or_key_changes(self):
        dialog = _dialog()
        self.addCleanup(dialog.reject)
        dialog.show()
        APP.processEvents()
        dialog.provider_combo.setCurrentIndex(dialog.provider_combo.findData("custom"))
        dialog.base_url_edit.setText("http://127.0.0.1:9/v1")
        dialog.model_edit.setText("proxy-model")
        dialog.key_edit.setText("sk-custom-old")
        started = threading.Event()
        release = threading.Event()
        self.addCleanup(release.set)
        records = []
        _capture_requests(self, records, started=started, release=release)
        dialog._on_test()
        self.assertTrue(started.wait(3))
        dialog.key_edit.setText("sk-custom-new")
        release.set()
        _wait_probe(dialog)
        self.assertIsNone(dialog._accepted)
        self.assertTrue(dialog._btn_save.isHidden())
        self.assertNotIn("密钥可用", dialog.status.text())
        self.assertEqual(records[0]["auth"], "Bearer sk-custom-old")
        self.assertEqual(records[0]["url"], "http://127.0.0.1:9/v1/chat/completions")
        self.assertEqual(records[0]["body"]["model"], "proxy-model")

        started.clear()
        release.clear()
        dialog.key_edit.setText("sk-custom-example")
        dialog._on_test()
        self.assertTrue(started.wait(3))
        dialog.provider_combo.setCurrentIndex(dialog.provider_combo.findData("moonshot"))
        dialog.key_edit.setText("sk-kimi-example")
        release.set()
        _wait_probe(dialog)
        self.assertIsNone(dialog._accepted)
        self.assertTrue(dialog._btn_save.isHidden())
        self.assertEqual(dialog._draft().provider_id, "moonshot")
        self.assertEqual(dialog._draft().base_url, "https://api.moonshot.cn/v1")
        self.assertEqual(dialog._draft().api_key, "sk-kimi-example")
        self.assertEqual(records[1]["auth"], "Bearer sk-custom-example")
        self.assertEqual(records[1]["url"], "http://127.0.0.1:9/v1/chat/completions")
        self.assertNotIn("api.moonshot.cn", records[1]["url"])
        dialog.provider_combo.setCurrentIndex(dialog.provider_combo.findData("custom"))
        restored = dialog._draft()
        self.assertEqual(restored.base_url, "http://127.0.0.1:9/v1")
        self.assertEqual(restored.model, "proxy-model")
        self.assertEqual(restored.api_key, "sk-custom-example")


class TutorialLayoutTests(_TempAppDir):
    def test_deepseek_steps_are_vertical_and_name_the_buttons(self):
        dialog = _dialog()
        self.addCleanup(dialog.reject)
        dialog.show()
        APP.processEvents()
        self.assertEqual(dialog.link_btn.text(), "去 DeepSeek 官网创建密钥")
        self.assertEqual(dialog.copy_link_btn.text(), "复制官网地址")
        labels = [button.text() for button in dialog.findChildren(type(dialog.link_btn))]
        self.assertIn("先去整理", labels)
        dialog.tutorial_btn.setChecked(True)
        for _ in range(4):
            APP.processEvents()
        steps = dialog.tutorial_steps.labels
        self.assertEqual(len(steps), 4)
        self.assertIn("登录开放平台", steps[0].text())
        self.assertIn("API Keys", steps[1].text())
        self.assertIn("Create new API key", steps[1].text())
        self.assertIn("复制密钥", steps[2].text())
        self.assertIn("回归档盒", steps[3].text())
        for label in steps:
            self.assertTrue(label.wordWrap())
            self.assertNotEqual(label.maximumWidth(), 168)
        self.assertGreaterEqual(dialog.width(), 700)
        self._assert_steps_readable(dialog, steps)
        self._assert_controls_visible(dialog)
        dialog.resize(560, dialog.height())
        for _ in range(4):
            APP.processEvents()
        self.assertLessEqual(dialog.width(), 560)
        self._assert_steps_readable(dialog, steps)
        self._assert_controls_visible(dialog)

    def _assert_controls_visible(self, dialog):
        cancel = next(
            button for button in dialog.findChildren(type(dialog.link_btn))
            if button.text() == "先去整理")
        for widget in (
            dialog.key_edit, dialog.btn_test, dialog.link_btn,
            dialog.copy_link_btn, cancel,
        ):
            self.assertTrue(
                self._fully_inside(dialog, widget),
                getattr(widget, "text", lambda: widget)(),
            )

    def _assert_steps_readable(self, dialog, steps):
        boxes = []
        for label in steps:
            wrapped = label.heightForWidth(max(1, label.width()))
            self.assertGreaterEqual(label.height() + 1, wrapped, label.text())
            top = label.mapTo(dialog, label.rect().topLeft()).y()
            boxes.append((top, top + label.height()))
            self.assertGreater(label.height(), 20, label.text())
        self.assertLess(boxes[0][0], boxes[-1][0])
        for earlier, later in zip(boxes, boxes[1:]):
            self.assertLessEqual(earlier[1], later[0] + 1)

    def _fully_inside(self, dialog, widget) -> bool:
        if not widget.isVisible():
            return False
        top = widget.mapTo(dialog, widget.rect().topLeft())
        return top.y() >= 0 and top.y() + widget.height() <= dialog.height() + 2


class OllamaRequestMatchTests(_TempAppDir):
    def test_selected_model_matches_the_copied_prompt_and_the_probe(self):
        from PySide6.QtGui import QGuiApplication

        dialog = _dialog(AiSettings(
            provider_id="ollama", model="llama3.2",
            base_url="http://127.0.0.1:11434/v1"))
        self.addCleanup(dialog.reject)
        dialog.show()
        APP.processEvents()
        dialog.model_pick.setCurrentText("qwen2.5:3b")
        dialog._copy_agent_prompt()
        copied = QGuiApplication.clipboard().text()
        self.assertIn("qwen2.5:3b", copied)
        self.assertIn("qwen2.5:3b", dialog.status.text())
        self.assertEqual(dialog._ollama_model(), "qwen2.5:3b")
        self.assertIn(dialog._ollama_model(), copied)
        records = []
        _capture_requests(self, records)
        dialog._on_test()
        _wait_probe(dialog)
        self.assertEqual(records[0]["body"]["model"], "qwen2.5:3b")
        self.assertIn("127.0.0.1:11434/v1/chat/completions", records[0]["url"])
        self.assertEqual(records[0]["auth"], "")
        self.assertIn(records[0]["body"]["model"], copied)


def _sha256(path: str) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        digest.update(handle.read())
    return digest.hexdigest()


class AiTargetRuleTests(unittest.TestCase):
    def test_classification_follows_the_folder_the_user_already_chose(self):
        import main
        from ai_fallback import allowed_pairs, apply_ai_fallback
        from planner import (
            MODE_BY_DIRECTION_SEMESTER, _build_target_dir_v2,
            _strip_target_root_prefix, plan_target_base, retarget_plan,
        )
        from PySide6.QtWidgets import QTextEdit

        direction, category = next(
            pair for pair in allowed_pairs() if pair[0] == "竞赛")
        window = main.MainWindow()
        self.addCleanup(window.close)

        def run(other_folder: bool):
            root = tempfile.mkdtemp(prefix="ab_ai_target_")
            self.addCleanup(shutil.rmtree, root, True)
            source = os.path.join(root, "来源")
            os.makedirs(source)
            name = "synth-q7.txt"
            payload = "zzzz qqqq 合成样本。\n"
            src_path = os.path.join(source, name)
            with open(src_path, "w", encoding="utf-8") as handle:
                handle.write(payload)
            source_sha = _sha256(src_path)
            scanned = scan_directory(source)
            plan = generate_plan(scanned, MODE_BY_DIRECTION_SEMESTER, [])
            item = next(entry for entry in plan.items if entry.file.filename == name)
            self.assertEqual(item.direction, "待定", item.rule_applied)
            expected_dir = _build_target_dir_v2(
                direction, item.semester or "", category, item.file_type)
            existing_sha = ""
            existing = ""
            if other_folder:
                target = os.path.join(root, "目标库")
                os.makedirs(target)
                retarget_plan(plan, target)
                rel_dir = _strip_target_root_prefix(expected_dir).replace("/", os.sep)
                existing = os.path.join(target, rel_dir, name)
                os.makedirs(os.path.dirname(existing), exist_ok=True)
                with open(existing, "w", encoding="utf-8") as handle:
                    handle.write("目标库里原来的同名文件\n")
                existing_sha = _sha256(existing)

            def transport(_settings, _messages):
                return json.dumps({
                    "file": name,
                    "direction": direction,
                    "category": category,
                    "action": "move",
                    "evidence": "正文能对上这个分类",
                }, ensure_ascii=False)

            apply_ai_fallback(
                plan,
                AiSettings(
                    provider_id="deepseek", base_url=DEEPSEEK_BASE,
                    model="deepseek-flash", api_key="sk-example", enabled=True),
                transport=transport,
                require_evidence=True,
            )
            item = next(entry for entry in plan.items if entry.file.filename == name)
            self.assertEqual(item.direction, direction)
            self.assertEqual(item.category, category)
            self.assertTrue(item.selected)
            self.assertEqual(_sha256(src_path), source_sha)
            if other_folder:
                self.assertNotIn("_已整理", item.target_rel_path.replace("\\", "/"))
                self.assertTrue(item.conflict_with_existing)
                self.assertIn("(1)", item.target_filename)
                self.assertEqual(_sha256(existing), existing_sha)
            else:
                self.assertTrue(
                    item.target_rel_path.replace("\\", "/").startswith("_已整理/"))
                self.assertFalse(os.path.isfile(
                    os.path.join(source, item.target_rel_path)))

            window.current_plan = plan
            window._plan_valid = True
            window._populate_table(plan)
            row = next(index for index, entry in enumerate(plan.items)
                       if entry.file.filename == name)
            window._ensure_plan_row(row)
            preview_name = window.table.item(row, 2).text()
            self.assertIn(item.target_filename, preview_name)
            expected_abs = os.path.normpath(os.path.join(
                plan_target_base(plan), item.target_rel_path))
            self.assertEqual(
                os.path.normcase(window._abs_target_path(item)),
                os.path.normcase(expected_abs))
            if other_folder:
                self.assertEqual(window._plan_row_status(item), "将改名")
                self.assertEqual(
                    os.path.normcase(window._conflict_existing_path(item)),
                    os.path.normcase(existing))
                self.assertNotIn("_已整理", expected_abs)
            else:
                self.assertEqual(window._plan_row_status(item), "将移动")
                self.assertIn("_已整理", expected_abs)

            box = main.ExecuteConfirmDialog(plan.root, plan)
            self.addCleanup(box.close)
            file_text = "\n".join(
                edit.toPlainText() for edit in box.findChildren(QTextEdit))
            self.assertIn(expected_abs, file_text)
            self.assertEqual(_sha256(src_path), source_sha)
            if other_folder:
                self.assertEqual(_sha256(existing), existing_sha)
                self.assertNotIn(os.path.join(target, "_已整理"), file_text)

            storage = Storage(source)
            self.addCleanup(storage.close)
            result = execute_plan(plan, storage)
            self.assertEqual(result.errors, [])
            self.assertFalse(os.path.isfile(src_path))
            self.assertTrue(os.path.isfile(expected_abs))
            self.assertEqual(_sha256(expected_abs), source_sha)
            if other_folder:
                self.assertEqual(_sha256(existing), existing_sha)
                self.assertFalse(os.path.isdir(os.path.join(target, "_已整理")))
            undo = undo_latest_batch(storage)
            self.assertEqual(undo.errors_list, [])
            self.assertGreaterEqual(undo.restored, 1)
            self.assertTrue(os.path.isfile(src_path))
            self.assertEqual(_sha256(src_path), source_sha)
            self.assertFalse(os.path.isfile(expected_abs))
            if other_folder:
                self.assertEqual(_sha256(existing), existing_sha)

        run(False)
        run(True)


class ConsentRequestMatchTests(_TempAppDir):
    def _ready(self):
        return AiSettings(
            provider_id="deepseek", base_url=DEEPSEEK_BASE,
            model="deepseek-flash", api_key="sk-example", enabled=False)

    def test_pending_and_checkbox_send_only_the_confirmed_fields(self):
        import ai_fallback
        import main
        from planner import MODE_BY_DIRECTION_SEMESTER

        calls = []
        original = ai_fallback.chat_completion

        def fake(_settings, messages, **_kwargs):
            calls.append(messages)
            direction, category = ai_fallback.allowed_pairs()[0]
            return json.dumps({
                "file": "笔记.txt",
                "direction": direction,
                "category": category,
                "action": "move",
                "evidence": "正文写明这是课堂笔记",
            }, ensure_ascii=False)

        ai_fallback.chat_completion = fake
        self.addCleanup(lambda: setattr(ai_fallback, "chat_completion", original))

        window = main.MainWindow()
        self.addCleanup(window.close)
        plan = _pending_plan(self._tmp.name)
        window.current_plan = plan
        window._plan_valid = True
        window._ai_settings = self._ready()
        window._ask_ai_consent = lambda: False
        window.on_classify_pending_with_ai()
        self.assertEqual(calls, [])
        self.assertEqual(plan.items[0].direction, "待定")

        window._ask_ai_consent = lambda: True
        window.on_classify_pending_with_ai()
        self.assertEqual(len(calls), 1)
        user = calls[0][-1]["content"]
        consent = window._ai_consent_text("classify")
        for field in ("文件名", "相对路径", "文件类型", "正文", "不会上传整个文件"):
            self.assertIn(field, consent)
        self.assertIn("笔记.txt", user)
        self.assertIn("文档", user)
        self.assertIn("合成正文", user)
        self.assertNotIn(plan.items[0].file.abs_path, user)
        self.assertNotIn("sk-example", user)

        window2 = main.MainWindow()
        self.addCleanup(window2.close)
        window2._ai_settings = self._ready()
        before = len(calls)
        window2._ask_ai_consent = lambda: False
        window2.ai_check.setChecked(True)
        APP.processEvents()
        self.assertFalse(window2.ai_check.isChecked())
        self.assertFalse(window2._ai_settings.enabled)
        self.assertIsNone(window2._file_ai_for_plan(MODE_BY_DIRECTION_SEMESTER))
        self.assertEqual(len(calls), before)

        window2._ask_ai_consent = lambda: True
        window2.ai_check.setChecked(True)
        APP.processEvents()
        self.assertTrue(window2._ai_settings.enabled)
        settings = window2._file_ai_for_plan(MODE_BY_DIRECTION_SEMESTER)
        self.assertIsNotNone(settings)
        # 待定处已经问过同一份文件，结果会进缓存。开关这条用另一份，
        # 同意之后必须真的再发一次，不能把缓存复用当成已经发送。
        checkbox_plan = _pending_plan(os.path.join(self._tmp.name, "开关"))
        checkbox_plan.items[0].content_text = "合成正文：开关路径单独发送。"
        ai_fallback.apply_ai_fallback(
            checkbox_plan, settings, require_evidence=True)
        self.assertEqual(len(calls), before + 1)
        sent = calls[-1][-1]["content"]
        checkbox_consent = window2._ai_consent_text("classify")
        self.assertIn("文件名", checkbox_consent)
        self.assertIn("笔记.txt", sent)
        self.assertIn("开关路径单独发送", sent)
        self.assertNotIn("sk-example", sent)
        self.assertNotIn(checkbox_plan.items[0].file.abs_path, sent)

    def test_folder_ai_and_root_steward_wait_for_the_same_confirmation(self):
        import ai_consult
        import main
        from ai_consult_dialog import AiConsultDialog

        root = tempfile.mkdtemp(prefix="ab_consult_")
        self.addCleanup(shutil.rmtree, root, True)
        secret = "CONSULT-BODY-ZZQ-991 这段正文不应该被发送。"
        with open(os.path.join(root, "课堂笔记.txt"), "w", encoding="utf-8") as handle:
            handle.write(secret)
        calls = []
        original = ai_consult.chat_completion

        def fake(_settings, messages, **_kwargs):
            calls.append(messages)
            return "可以先按现有课程目录整理。"

        ai_consult.chat_completion = fake
        self.addCleanup(lambda: setattr(ai_consult, "chat_completion", original))

        def wait_scan(dialog):
            worker = getattr(dialog, "_scan_worker", None)
            if worker is not None:
                worker.wait(8000)
            for _ in range(20):
                APP.processEvents()

        def wait_chat(dialog):
            for _ in range(40):
                APP.processEvents()
                worker = getattr(dialog, "_chat_worker", None)
                if worker is not None and worker.wait(100):
                    APP.processEvents()
                    if calls:
                        return
            APP.processEvents()

        for role in ("folder", "root"):
            window = main.MainWindow()
            self.addCleanup(window.close)
            window._ai_settings = self._ready()
            window._ask_ai_consent = lambda: False
            dialog = AiConsultDialog(window, root, role=role)
            self.addCleanup(dialog.close)
            before = len(calls)
            dialog.start_scan_and_analyze()
            wait_scan(dialog)
            self.assertEqual(len(calls), before, role)
            consent = window._ai_consent_text("consult")
            for field in ("绝对路径", "文件名", "不会上传文件正文"):
                self.assertIn(field, consent)

            window._ai_consent_scenes.clear()
            window._ask_ai_consent = lambda: True
            dialog.start_scan_and_analyze()
            wait_chat(dialog)
            self.assertEqual(len(calls), before + 1, role)
            user = calls[-1][-1]["content"]
            self.assertIn(os.path.abspath(root), user)
            self.assertIn("课堂笔记.txt", user)
            self.assertNotIn(secret, user)
            self.assertNotIn("sk-example", user)
            self.assertIn("consult", window._ai_consent_scenes)


class FirstCardRestartTests(_TempAppDir):
    def test_cancel_save_and_organize_restart_in_separate_processes(self):
        import subprocess
        script = r"""
import os, sys
os.environ["QT_QPA_PLATFORM"] = "offscreen"
sys.path.insert(0, os.environ["SRC"])
from PySide6.QtWidgets import QApplication, QWidget
app = QApplication([])
import onboarding_guide
import product_prefs
from ai_fallback import AiSettings, load_settings
from ai_settings_dialog import AiSettingsDialog

mode = sys.argv[1]

def host():
    widget = QWidget()
    widget.resize(900, 640)
    widget._guide_auto = False
    widget.show()
    app.processEvents()
    return widget

if mode == "cancel":
    widget = host()
    def cancel():
        dialog = AiSettingsDialog(AiSettings())
        dialog.reject()
        return False
    widget.on_ai_settings = cancel
    card = onboarding_guide.NetworkAiCard(widget)
    card._configure()
    assert card.finished is False
    assert product_prefs.load_prefs().network_ai_card_dismissed is False
elif mode == "reopen-cancel":
    widget = host()
    onboarding_guide.schedule_first_run_guide(widget, delay_ms=0)
    for _ in range(10):
        app.processEvents()
    card = getattr(widget, "_network_ai_card", None)
    assert card is not None and card.finished is False
    assert product_prefs.load_prefs().network_ai_card_dismissed is False
elif mode == "save":
    widget = host()
    def accept():
        dialog = AiSettingsDialog(AiSettings())
        dialog.key_edit.setText("sk-restart-example")
        dialog._accepted = dialog._stamp()
        dialog._on_save()
        assert dialog.result() == 1
        loaded = load_settings()
        assert loaded.enabled is False
        assert loaded.api_key == "sk-restart-example"
        dialog.close()
        return True
    widget.on_ai_settings = accept
    card = onboarding_guide.NetworkAiCard(widget)
    card._configure()
    assert product_prefs.load_prefs().network_ai_card_dismissed is True
elif mode == "reopen-save":
    import main
    window = main.MainWindow()
    assert window.ai_check.isChecked() is False
    assert window._ai_settings.enabled is False
    assert window._ai_settings.api_key == "sk-restart-example"
    onboarding_guide.schedule_first_run_guide(window, delay_ms=0)
    for _ in range(10):
        app.processEvents()
    card = getattr(window, "_network_ai_card", None)
    assert card is None or card.finished
    window.close()
elif mode == "organize":
    widget = host()
    card = onboarding_guide.NetworkAiCard(widget)
    card._organize()
    assert card.finished is True
    prefs = product_prefs.load_prefs()
    assert prefs.network_ai_card_dismissed is True
    assert prefs.guide_seen == ""
elif mode == "reopen-organize":
    widget = host()
    onboarding_guide.schedule_first_run_guide(widget, delay_ms=0)
    for _ in range(10):
        app.processEvents()
    assert getattr(widget, "_network_ai_card", None) is None
    guide = widget._first_run_guide
    assert guide._step.phase == "choose"
    loaded = load_settings()
    assert loaded.enabled is False
    assert loaded.api_key == ""
else:
    raise SystemExit("unknown mode " + mode)
print("OK", mode)
"""
        base = tempfile.mkdtemp(prefix="ab_card_restart_")
        self.addCleanup(shutil.rmtree, base, True)

        def run(folder, mode):
            env = os.environ.copy()
            env["ARCHIVEBOX_APP_DIR"] = folder
            env["SRC"] = SRC
            env["QT_QPA_PLATFORM"] = "offscreen"
            proc = subprocess.run(
                [sys.executable, "-c", script, mode],
                env=env, capture_output=True, text=True, timeout=90,
            )
            self.assertEqual(
                proc.returncode, 0,
                f"{mode}\n{proc.stdout}\n{proc.stderr}",
            )
            self.assertIn(f"OK {mode}", proc.stdout)

        cancel_dir = os.path.join(base, "cancel")
        save_dir = os.path.join(base, "save")
        organize_dir = os.path.join(base, "organize")
        for folder in (cancel_dir, save_dir, organize_dir):
            os.makedirs(folder)
        run(cancel_dir, "cancel")
        run(cancel_dir, "reopen-cancel")
        run(save_dir, "save")
        run(save_dir, "reopen-save")
        run(organize_dir, "organize")
        run(organize_dir, "reopen-organize")


if __name__ == "__main__":
    unittest.main()
