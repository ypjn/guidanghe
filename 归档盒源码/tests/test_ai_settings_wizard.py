"""联网 AI 配置：厂商选择决定密钥去向，Ollama 说明要有基础或请助手。"""
from __future__ import annotations

import os
import sys
import tempfile
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

SRC = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, SRC)

from PySide6.QtWidgets import QApplication  # noqa: E402

APP = QApplication.instance() or QApplication([])

from ai_fallback import AiSettings, get_provider, load_settings  # noqa: E402
from ai_settings_dialog import OLLAMA_AGENT_PROMPT, AiSettingsDialog  # noqa: E402


class WizardTests(unittest.TestCase):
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

    def test_default_provider_is_recommended_deepseek(self):
        dialog = AiSettingsDialog(AiSettings())
        self.addCleanup(dialog.reject)
        self.assertEqual(dialog.provider_combo.currentData(), "deepseek")
        self.assertEqual(dialog.provider_combo.currentText(), "DeepSeek（推荐）")
        self.assertFalse(dialog._btn_save.isVisible())
        self.assertIn("DeepSeek", dialog.link_btn.text())
        self.assertIn("platform.deepseek.com", get_provider("deepseek").key_page_url)
        self.assertFalse(dialog.link_btn.isHidden())

    def test_selected_vendor_keeps_its_key(self):
        dialog = AiSettingsDialog(AiSettings())
        self.addCleanup(dialog.reject)
        dialog.provider_combo.setCurrentIndex(dialog.provider_combo.findData("openai"))
        dialog.key_edit.setText("sk-from-openai-not-deepseek")
        dialog._probe_stamp = dialog._stamp()
        dialog._btn_save.setVisible(True)
        dialog._on_save()
        saved = dialog.result_settings()
        self.assertEqual(saved.provider_id, "openai")
        self.assertEqual(saved.base_url, "https://api.openai.com/v1")
        self.assertEqual(saved.api_key, "sk-from-openai-not-deepseek")
        self.assertFalse(saved.enabled)
        loaded = load_settings()
        self.assertEqual(loaded.provider_id, "openai")
        self.assertEqual(loaded.base_url, "https://api.openai.com/v1")

    def test_ollama_explains_the_local_setup(self):
        dialog = AiSettingsDialog(AiSettings(provider_id="ollama"))
        self.addCleanup(dialog.reject)
        self.assertFalse(dialog.ollama_box.isHidden())
        self.assertIn("WorkBuddy", dialog.ollama_box.text())
        self.assertIn("有基础", dialog.btn_show_local.text())
        self.assertTrue(dialog.key_edit.isHidden())
        self.assertIn("Ollama", OLLAMA_AGENT_PROMPT)
        self.assertTrue(dialog.link_btn.isHidden())
