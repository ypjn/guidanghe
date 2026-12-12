"""AI 厂商识别与设置持久化。"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ["ARCHIVEBOX_APP_DIR"] = tempfile.mkdtemp(prefix="archivebox_ai_detect_")

SRC = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, SRC)

from ai_fallback import (  # noqa: E402
    DEEPSEEK_BASE, DEEPSEEK_MODEL, AiSettings,
    detect_from_paste, load_settings, save_settings,
)


class AiProviderDetectTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from PySide6.QtWidgets import QApplication
        cls.app = QApplication.instance() or QApplication([])

    def test_empty_input_and_url_do_not_claim_a_working_connection(self):
        from ai_settings_dialog import AiSettingsDialog
        dialog = AiSettingsDialog(AiSettings())
        self.addCleanup(dialog.deleteLater)
        with patch("ai_fallback.urllib.request.urlopen") as network:
            dialog.btn_detect.click()
            self.assertIn("粘贴区为空", dialog.detect_label.text())
            self.assertIn("尚未验证连接", dialog.detect_label.text())
            dialog.paste_edit.setPlainText(DEEPSEEK_BASE)
            dialog.btn_detect.click()
            self.assertIn("DeepSeek", dialog.detect_label.text())
            self.assertIn("尚未验证连接", dialog.detect_label.text())
            self.assertFalse(dialog.key_edit.text())
            self.assertFalse(dialog.enabled_check.isChecked())
            self.assertFalse(dialog.paste_edit.toPlainText())
            network.assert_not_called()

    def test_bare_key_keeps_explicit_endpoint_and_is_not_echoed(self):
        from ai_settings_dialog import AiSettingsDialog
        dialog = AiSettingsDialog(AiSettings(provider_id="custom",
            base_url="https://example.invalid/v1", model="demo-model"))
        self.addCleanup(dialog.deleteLater)
        value = "sk-" + "example" * 3
        dialog.paste_edit.setPlainText(value)
        dialog.btn_detect.click()
        self.assertEqual(dialog.base_url_edit.text(), "https://example.invalid/v1")
        self.assertEqual(dialog.model_edit.text(), "demo-model")
        self.assertEqual(dialog.key_edit.text(), value)
        self.assertNotIn(value, dialog.detect_label.text())
        self.assertFalse(dialog.paste_edit.toPlainText())
        dialog.paste_edit.setPlainText(DEEPSEEK_BASE)
        dialog.btn_detect.click()
        self.assertFalse(dialog.key_edit.text())

    def test_guide_routes_to_settings_only_on_explicit_menu_action(self):
        from PySide6.QtWidgets import QDialog, QPushButton
        from ai_guide import AiGuideDialog
        from main import MainWindow
        from unittest.mock import Mock
        host = MainWindow()
        self.addCleanup(host.close)
        for from_menu, text in [(True, "打开配置"), (False, "返回配置")]:
            guide = AiGuideDialog(host, from_menu=from_menu)
            self.assertEqual(guide.findChild(QPushButton).text(), text)
            guide.deleteLater()
        host.on_ai_settings = Mock()
        with patch.object(AiGuideDialog, "exec", side_effect=[
                QDialog.DialogCode.Rejected, QDialog.DialogCode.Accepted]):
            host.on_ai_guide()
            host.on_ai_settings.assert_not_called()
            host.on_ai_guide()
            host.on_ai_settings.assert_called_once_with()

    def test_workbench_demo_is_offline_and_does_not_create_a_plan(self):
        from main import MainWindow
        from assistant_dialog import AssistantDialog
        host = MainWindow()
        self.addCleanup(host.close)
        with patch("ai_fallback.urllib.request.urlopen") as network, \
                patch("ai_guide.QMessageBox.information") as message:
            workbench = AssistantDialog(host)
            self.addCleanup(workbench.close)
            workbench.btn_demo.click()
            self.assertIn("预设示例", message.call_args.args[2])
            self.assertIn("不联网", message.call_args.args[2])
            self.assertIsNone(host.current_plan)
            network.assert_not_called()

    def test_only_legacy_official_deepseek_settings_are_upgraded(self):
        from ai_guide import _PAGE
        self.assertEqual(AiSettings().model, "deepseek-flash")
        self.assertIn("deepseek-flash", _PAGE)
        self.assertNotIn("deepseek-chat", _PAGE)
        for provider, url, model, expected in [
            ("deepseek", "https://api.deepseek.com/v1", "deepseek-chat", "deepseek-flash"),
            ("deepseek", "https://api.deepseek.com", "deepseek-v4-pro", "deepseek-v4-pro"),
            ("custom", "https://example.invalid/v1", "deepseek-chat", "deepseek-chat"),
            ("custom", "https://api.deepseek.com/v1", "deepseek-chat", "deepseek-chat"),
            ("deepseek", "https://example.invalid/v1", "deepseek-chat", "deepseek-chat"),
        ]:
            with self.subTest(provider=provider, url=url, model=model):
                save_settings(AiSettings(provider_id=provider, base_url=url, model=model))
                path = os.path.join(os.environ["ARCHIVEBOX_APP_DIR"], "ai.json")
                with open(path, "rb") as f:
                    before = f.read()
                loaded = load_settings()
                self.assertEqual(loaded.model, expected)
                self.assertEqual(loaded.base_url, url)
                with open(path, "rb") as f:
                    self.assertEqual(f.read(), before)
        detected = detect_from_paste(
            'curl https://api.deepseek.com/v1/chat/completions -d \'{"model":"deepseek-chat"}\'')
        self.assertEqual(detected.model, "deepseek-flash")

    def test_deepseek_request_shape_does_not_leak_to_other_providers(self):
        from ai_fallback import chat_completion
        import io
        messages = [{"role": "user", "content": "虚构的高数笔记"}]
        for settings in (AiSettings(api_key="example"),
                         AiSettings(provider_id="custom", base_url="https://example.invalid/v1",
                                    model="deepseek-chat", api_key="example")):
            with patch("ai_fallback.urllib.request.urlopen", return_value=io.BytesIO(
                    b'{"choices":[{"message":{"content":"ok"}}]}')) as request:
                self.assertEqual(chat_completion(settings, messages), "ok")
                request.assert_called_once()
                sent = request.call_args.args[0]
                payload = json.loads(sent.data)
                if settings.provider_id == "deepseek":
                    self.assertEqual(sent.full_url, "https://api.deepseek.com/chat/completions")
                    self.assertEqual(payload["model"], "deepseek-flash")
                    self.assertEqual(payload["thinking"], {"type": "disabled"})
                else:
                    self.assertEqual(payload["model"], "deepseek-chat")
                    self.assertNotIn("thinking", payload)

    def test_detect_deepseek_key_defaults(self):
        detected = detect_from_paste("sk-deepseekdemo1234567890")
        self.assertEqual(detected.provider_id, "deepseek")
        self.assertEqual(detected.base_url, DEEPSEEK_BASE)
        self.assertEqual(detected.model, DEEPSEEK_MODEL)
        self.assertTrue(detected.api_key.startswith("sk-"))

    def test_detect_openrouter_prefix(self):
        detected = detect_from_paste("sk-or-v1-abcdef0123456789")
        self.assertEqual(detected.provider_id, "openrouter")
        self.assertIn("openrouter.ai", detected.base_url)

    def test_detect_curl_script_moonshot(self):
        script = """
        curl https://api.moonshot.cn/v1/chat/completions \\
          -H "Authorization: Bearer sk-moonshotdemo123456" \\
          -d '{"model":"moonshot-v1-8k","messages":[]}'
        """
        detected = detect_from_paste(script)
        self.assertEqual(detected.provider_id, "moonshot")
        self.assertEqual(detected.api_key, "sk-moonshotdemo123456")
        self.assertEqual(detected.model, "moonshot-v1-8k")
        self.assertTrue(detected.base_url.startswith("https://api.moonshot.cn"))

    def test_detect_dashscope_url(self):
        detected = detect_from_paste(
            "https://dashscope.aliyuncs.com/compatible-mode/v1\nsk-qwendemo123456789")
        self.assertEqual(detected.provider_id, "dashscope")
        self.assertIn("dashscope", detected.base_url)

    def test_save_load_keeps_custom_endpoint(self):
        settings = AiSettings(
            provider_id="openai",
            base_url="https://api.openai.com/v1",
            model="gpt-4o-mini",
            api_key="sk-openaidemo123456",
            enabled=True,
            setup_dismissed=True,
        )
        save_settings(settings)
        loaded = load_settings()
        self.assertEqual(loaded.provider_id, "openai")
        self.assertEqual(loaded.base_url, "https://api.openai.com/v1")
        self.assertEqual(loaded.model, "gpt-4o-mini")
        self.assertEqual(loaded.api_key, "sk-openaidemo123456")
        self.assertTrue(loaded.enabled)
        self.assertTrue(loaded.setup_dismissed)
        path = os.path.join(os.environ["ARCHIVEBOX_APP_DIR"], "ai.json")
        with open(path, encoding="utf-8") as handle:
            raw = json.load(handle)
        self.assertEqual(raw["provider_id"], "openai")


if __name__ == "__main__":
    unittest.main()
