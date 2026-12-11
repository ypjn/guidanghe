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
from ai_fallback import (  # noqa: E402
    DEEPSEEK_BASE, DEEPSEEK_MODEL, AiSettings, AiStop, _http_failure,
    _request_body, get_provider, load_settings,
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
        original = urllib.request.urlopen

        def capture(request, timeout=20):
            seen.append(request.get_header("Authorization") or "")
            return original(request, timeout=timeout)

        urllib.request.urlopen = capture
        self.addCleanup(lambda: setattr(urllib.request, "urlopen", original))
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


if __name__ == "__main__":
    unittest.main()
