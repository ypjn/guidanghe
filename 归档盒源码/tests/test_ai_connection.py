"""AI 连接自检：地址校验、本机免 Key、连接测试只发固定试句、错误码可读。

对应移植自发布线的「测试连接」能力；不改数据、不读目录。
"""

from __future__ import annotations

import io
import json
import os
import sys
import unittest
import urllib.error
from unittest.mock import patch

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import json as _json  # noqa: E402
import tempfile  # noqa: E402
from unittest.mock import patch as _patch  # noqa: E402

from ai_fallback import (  # noqa: E402
    DEEPSEEK_MODEL, AiSettings, AiStop, detect_from_paste, is_loopback_api,
    load_settings, test_ai_connection, valid_api_base_url,
)


def _reply(text="OK"):
    return io.BytesIO(
        json.dumps({"choices": [{"message": {"content": text}}]}).encode("utf-8"))


class ModelDefaultTests(unittest.TestCase):
    def _load(self, payload):
        directory = tempfile.mkdtemp(prefix="archivebox_ai_model_")
        path = os.path.join(directory, "ai.json")
        with open(path, "w", encoding="utf-8") as handle:
            _json.dump(payload, handle, ensure_ascii=False)
        with _patch("ai_fallback._settings_path", return_value=path):
            return load_settings()

    def test_default_model_is_flash(self):
        self.assertEqual(DEEPSEEK_MODEL, "deepseek-flash")
        self.assertEqual(AiSettings().model, "deepseek-flash")

    def test_legacy_name_migrates_only_on_official_deepseek(self):
        legacy = {"provider_id": "deepseek", "model": "deepseek-chat",
                  "base_url": "https://api.deepseek.com/v1"}
        self.assertEqual(self._load(legacy).model, "deepseek-flash")
        custom = {"provider_id": "custom", "model": "deepseek-chat",
                  "base_url": "https://api.example.com/v1"}
        self.assertEqual(self._load(custom).model, "deepseek-chat")
        lookalike = {"provider_id": "deepseek", "model": "deepseek-chat",
                     "base_url": "https://api.deepseek.com.cn/v1"}
        self.assertEqual(self._load(lookalike).model, "deepseek-chat")

    def test_paste_detection_also_gets_current_model(self):
        detected = detect_from_paste(
            "https://api.deepseek.com/v1  sk-0123456789abcdef")
        self.assertEqual(detected.model, "deepseek-flash")


class ApiUrlGuardTests(unittest.TestCase):
    def test_unsafe_or_incomplete_urls_are_rejected(self):
        for bad in ("", "   ", "http://", "ftp://127.0.0.1/v1", "file:///tmp/model",
                    "http://user:pass@127.0.0.1/v1", "http://127.0.0.1:0/v1",
                    "http://127.0.0.1:99999/v1", "http://127.0.0.1/v1?q=1",
                    "http://127.0.0.1/v1#frag"):
            with self.subTest(bad=bad):
                self.assertFalse(valid_api_base_url(bad))
        for good in ("http://127.0.0.1:1234/v1", "https://api.deepseek.com/v1",
                     "http://localhost:11434/v1"):
            with self.subTest(good=good):
                self.assertTrue(valid_api_base_url(good))

    def test_loopback_needs_real_local_host(self):
        for url in ("http://127.0.0.1:1234/v1", "http://localhost:11434/v1",
                    "http://[::1]:8080/v1"):
            with self.subTest(url=url):
                self.assertTrue(is_loopback_api(url))
        for url in ("https://api.deepseek.com/v1", "http://127.0.0.1.evil.com/v1",
                    "http://localhost@evil.example/v1", "not a url"):
            with self.subTest(url=url):
                self.assertFalse(is_loopback_api(url))


class KeyRulesTests(unittest.TestCase):
    def test_local_settings_ready_without_key(self):
        settings = AiSettings("http://127.0.0.1:1234/v1", "installed-model", "", False, "custom")
        self.assertTrue(settings.ready())

    def test_cloud_settings_still_need_key(self):
        self.assertFalse(AiSettings().ready())
        self.assertFalse(AiSettings("https://api.example.com/v1", "m", "", False, "custom").ready())


class ConnectionCheckTests(unittest.TestCase):
    def test_local_check_sends_short_fixed_prompt_without_bearer(self):
        settings = AiSettings("http://127.0.0.1:1234/v1", "installed-model", "", False, "custom")
        with patch("ai_fallback.urllib.request.build_opener") as factory:
            factory.return_value.open.return_value = _reply("OK")
            test_ai_connection(settings)
        request = factory.return_value.open.call_args.args[0]
        self.assertEqual(request.full_url, "http://127.0.0.1:1234/v1/chat/completions")
        self.assertFalse(request.has_header("Authorization"))
        self.assertEqual(json.loads(request.data), {
            "model": "installed-model", "temperature": 0.0, "max_tokens": 32,
            "messages": [{"role": "user", "content": "这是连接测试。只回复 OK。"}],
        })
        self.assertEqual(factory.return_value.open.call_args.kwargs["timeout"], 12)

    def test_cloud_check_requires_key_and_disables_thinking_on_deepseek(self):
        with patch("ai_fallback.urllib.request.urlopen") as send:
            with self.assertRaises(AiStop):
                test_ai_connection(AiSettings())
            send.assert_not_called()
            send.return_value = _reply("OK")
            test_ai_connection(AiSettings(api_key="synthetic"))
            request = send.call_args.args[0]
            self.assertEqual(request.get_header("Authorization"), "Bearer synthetic")
            self.assertEqual(json.loads(request.data)["thinking"], {"type": "disabled"})

    def test_cloud_check_does_not_add_thinking_for_other_providers(self):
        settings = AiSettings("https://api.example.com/v1", "m", "k", False, "custom")
        with patch("ai_fallback.urllib.request.urlopen") as send:
            send.return_value = _reply("OK")
            test_ai_connection(settings)
        self.assertNotIn("thinking", json.loads(send.call_args.args[0].data))

    def test_error_codes_map_to_actionable_messages(self):
        cases = {402: "余额不足", 404: "找不到接口或模型", 429: "限流"}
        for code, needle in cases.items():
            with self.subTest(code=code), patch("ai_fallback.urllib.request.urlopen") as send:
                send.side_effect = urllib.error.HTTPError(
                    "https://api.example.com/v1", code, "x", None, io.BytesIO(b""))
                with self.assertRaises(AiStop) as caught:
                    test_ai_connection(AiSettings("https://api.example.com/v1", "m", "k"))
                self.assertIn(needle, str(caught.exception))


if __name__ == "__main__":
    unittest.main()
