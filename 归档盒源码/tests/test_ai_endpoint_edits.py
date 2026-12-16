"""1.3 接口、凭据与连接测试绑定。

覆盖手动清空地址、改主机/端口/路径、切出切回、保存重开、
等价地址、旧配置迁移、连接测试迟到/取消，以及正常请求仍会发出。
全部使用合成配置和模拟发送器，不访问云端、不读取真实密钥。
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

SRC = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, SRC)

from PySide6.QtWidgets import QApplication, QMessageBox  # noqa: E402

APP = QApplication.instance() or QApplication([])

import ai_fallback
from ai_fallback import (  # noqa: E402
    DEEPSEEK_BASE, DEEPSEEK_MODEL, AiSettings, AiStop, apply_ai_fallback,
    apply_provider_defaults, chat_completion, endpoint_binding,
    endpoint_identity, get_provider, is_official_base, load_settings,
    parse_endpoint, probe_settings, save_settings,
)
from ai_settings_dialog import AiSettingsDialog  # noqa: E402
from planner import MODE_BY_DIRECTION_SEMESTER, OrganizePlan  # noqa: E402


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

    def write_config(self, payload) -> str:
        path = os.path.join(self._tmp.name, "ai.json")
        with open(path, "w", encoding="utf-8") as handle:
            if isinstance(payload, str):
                handle.write(payload)
            else:
                json.dump(payload, handle, ensure_ascii=False)
        return path

    def read_config(self) -> dict:
        with open(os.path.join(self._tmp.name, "ai.json"), encoding="utf-8") as handle:
            return json.load(handle)

    def write_bytes(self, payload: bytes) -> str:
        path = os.path.join(self._tmp.name, "ai.json")
        with open(path, "wb") as handle:
            handle.write(payload)
        return path

    def read_bytes(self) -> bytes:
        with open(os.path.join(self._tmp.name, "ai.json"), "rb") as handle:
            return handle.read()


class _CapturedResponse:
    def __init__(self, payload: bytes):
        self._payload = payload

    def read(self):
        return self._payload

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False


class _SimulatedSender:
    """记录接收端、调用次数和这次带出的模拟凭据。"""

    def __init__(self, release: threading.Event | None = None):
        self.records: list[dict] = []
        self.started = threading.Event()
        self.release = release
        self._lock = threading.Lock()

    def __call__(self, request, timeout=20):
        raw = request.data or b""
        try:
            body = json.loads(raw.decode("utf-8")) if raw else {}
        except (UnicodeDecodeError, json.JSONDecodeError):
            body = {}
        with self._lock:
            self.records.append({
                "url": request.full_url,
                "auth": request.get_header("Authorization") or "",
                "model": body.get("model", ""),
            })
        self.started.set()
        if self.release is not None and not self.release.wait(5):
            raise TimeoutError("模拟发送器没有收到放行信号")
        payload = json.dumps(
            {"choices": [{"message": {"content": "好"}}]},
            ensure_ascii=False,
        ).encode("utf-8")
        return _CapturedResponse(payload)


def _install_sender(test, sender: _SimulatedSender) -> None:
    original = ai_fallback._open_request
    ai_fallback._open_request = sender
    test.addCleanup(lambda: setattr(ai_fallback, "_open_request", original))


def _dialog(settings=None) -> AiSettingsDialog:
    dialog = AiSettingsDialog(settings or AiSettings())
    dialog.show()
    APP.processEvents()
    return dialog


def _wait_probe(dialog: AiSettingsDialog) -> None:
    probe = dialog._probe
    if probe is not None:
        probe.wait(5000)
    for _ in range(20):
        APP.processEvents()


def _save_accepted(dialog: AiSettingsDialog) -> None:
    dialog._accepted = dialog._stamp()
    dialog._on_save()


class ClearedAddressTests(_TempAppDir):
    def test_cleared_proxy_cannot_probe_save_or_send(self):
        self.write_config({
            "provider_id": "deepseek",
            "base_url": "https://proxy.example/v1",
            "model": "deepseek-chat",
            "api_key": "sk-proxy-old",
            "enabled": True,
        })
        loaded = load_settings()
        sender = _SimulatedSender()
        _install_sender(self, sender)
        dialog = _dialog(loaded)
        self.addCleanup(dialog.reject)
        self.assertEqual(dialog.base_url_edit.text(), "https://proxy.example/v1")

        dialog.base_url_edit.clear()
        draft = dialog._draft()
        self.assertEqual(draft.base_url, "")
        self.assertFalse(draft.ready())
        self.assertFalse(dialog.btn_test.isEnabled())

        # 空地址上重新输入的密钥，也不能跟着下一个手填主机走。
        dialog.key_edit.setText("sk-typed-without-address")
        dialog.base_url_edit.setText("https://other.example/v1")
        self.assertEqual(dialog._draft().api_key, "")
        dialog.base_url_edit.clear()

        dialog._on_test()
        APP.processEvents()
        self.assertEqual(sender.records, [], "地址清空后不应发出任何请求")

        warnings: list[str] = []
        original = QMessageBox.warning
        QMessageBox.warning = lambda *args, **kwargs: warnings.append(
            str(args[2] if len(args) > 2 else ""))
        try:
            dialog._on_save()
        finally:
            QMessageBox.warning = original
        self.assertTrue(warnings)
        self.assertIn("先点测试连接", warnings[0])

        save_settings(draft)
        reloaded = load_settings()
        self.assertEqual(reloaded.base_url, "")
        # 清空地址后凭据也不跟随空地址保存；原绑定只留在本次会话里。
        self.assertEqual(reloaded.api_key, "")
        self.assertFalse(reloaded.ready())
        self.assertFalse(reloaded.enabled)

        with self.assertRaises(AiStop):
            probe_settings(reloaded, timeout=1)
        with self.assertRaises(AiStop):
            chat_completion(reloaded, [{"role": "user", "content": "你好"}], timeout=1)
        plan = OrganizePlan(
            root="/tmp", mode=MODE_BY_DIRECTION_SEMESTER, rules=[], items=[])
        calls: list[int] = []
        note = apply_ai_fallback(
            plan, reloaded, transport=lambda *_args: calls.append(1) or "{}")
        self.assertIn("未开启", note)
        self.assertEqual(calls, [])
        self.assertEqual(sender.records, [])

    def test_cleared_proxy_stays_empty_after_switch_and_reload(self):
        self.write_config({
            "provider_id": "deepseek",
            "base_url": "https://proxy.example/v1",
            "model": "deepseek-chat",
            "api_key": "sk-proxy-old",
            "enabled": False,
        })
        dialog = _dialog(load_settings())
        self.addCleanup(dialog.reject)
        dialog.base_url_edit.clear()
        self.assertEqual(dialog._draft().base_url, "")

        dialog.provider_combo.setCurrentIndex(
            dialog.provider_combo.findData("moonshot"))
        dialog.provider_combo.setCurrentIndex(
            dialog.provider_combo.findData("deepseek"))
        self.assertEqual(dialog.base_url_edit.text(), "")
        self.assertEqual(dialog._draft().base_url, "")
        self.assertFalse(dialog._draft().ready())

        save_settings(dialog._draft())
        reloaded = load_settings()
        self.assertEqual(reloaded.base_url, "")
        again = _dialog(reloaded)
        self.addCleanup(again.reject)
        self.assertEqual(again.base_url_edit.text(), "")
        again.provider_combo.setCurrentIndex(
            again.provider_combo.findData("moonshot"))
        again.provider_combo.setCurrentIndex(
            again.provider_combo.findData("deepseek"))
        self.assertEqual(again.base_url_edit.text(), "")
        self.assertFalse(again._draft().ready())


class EditedEndpointTests(_TempAppDir):
    def _custom_dialog(self) -> AiSettingsDialog:
        dialog = _dialog(AiSettings(
            provider_id="custom",
            base_url="https://alpha.example/v1",
            model="alpha-model",
            api_key="sk-alpha-example",
        ))
        self.addCleanup(dialog.reject)
        return dialog

    def test_changing_host_port_or_path_drops_previous_key(self):
        sender = _SimulatedSender()
        _install_sender(self, sender)
        dialog = self._custom_dialog()
        self.assertEqual(dialog._draft().api_key, "sk-alpha-example")

        dialog.base_url_edit.setText("https://beta.example/v1")
        draft = dialog._draft()
        self.assertEqual(draft.api_key, "")
        self.assertFalse(draft.ready())
        self.assertFalse(dialog.btn_test.isEnabled())
        dialog._on_test()
        APP.processEvents()
        self.assertEqual(sender.records, [], "新主机不能使用旧凭据")

        dialog.key_edit.setText("sk-beta-example")
        dialog.base_url_edit.setText("https://beta.example:8443/v1")
        self.assertEqual(dialog._draft().api_key, "")
        dialog._on_test()
        APP.processEvents()
        self.assertEqual(sender.records, [], "新端口不能使用旧凭据")

        dialog.key_edit.setText("sk-beta-example")
        dialog.base_url_edit.setText("https://beta.example:8443/v2")
        self.assertEqual(dialog._draft().api_key, "")
        dialog._on_test()
        APP.processEvents()
        self.assertEqual(sender.records, [], "新服务路径不能使用旧凭据")

        dialog.key_edit.setText("sk-beta-example")
        dialog.base_url_edit.setText("http://beta.example:8443/v2")
        self.assertEqual(dialog._draft().api_key, "")
        dialog._on_test()
        APP.processEvents()
        self.assertEqual(sender.records, [], "换协议不能使用旧凭据")

        dialog.base_url_edit.setText("https://alpha.example/v1")
        restored = dialog._draft()
        self.assertEqual(restored.base_url, "https://alpha.example/v1")
        self.assertEqual(restored.api_key, "sk-alpha-example")
        self.assertTrue(restored.ready())
        dialog._on_test()
        _wait_probe(dialog)
        self.assertEqual(len(sender.records), 1)
        self.assertEqual(sender.records[0]["url"],
                         "https://alpha.example/v1/chat/completions")
        self.assertEqual(sender.records[0]["auth"], "Bearer sk-alpha-example")
        self.assertEqual(sender.records[0]["model"], "alpha-model")

    def test_equivalent_address_keeps_binding_and_sends_once(self):
        sender = _SimulatedSender()
        _install_sender(self, sender)
        dialog = self._custom_dialog()
        dialog.base_url_edit.setText("https://ALPHA.example:443/v1/")
        draft = dialog._draft()
        self.assertEqual(draft.base_url, "https://ALPHA.example:443/v1")
        self.assertEqual(draft.api_key, "sk-alpha-example")
        self.assertTrue(draft.ready())
        self.assertEqual(dialog.key_edit.text(), "sk-alpha-example")

        dialog._on_test()
        _wait_probe(dialog)
        self.assertEqual(len(sender.records), 1, "正常连接应恰好发出一次请求")
        # 请求地址由同一解析结果生成：主机小写、默认端口省略。
        self.assertEqual(sender.records[0]["url"],
                         "https://alpha.example/v1/chat/completions")
        self.assertEqual(sender.records[0]["auth"], "Bearer sk-alpha-example")
        self.assertEqual(sender.records[0]["model"], "alpha-model")
        self.assertEqual(dialog._accepted, dialog._stamp())
        self.assertFalse(dialog._btn_save.isHidden())
        self.assertFalse(dialog.result_settings().enabled)

        dialog.base_url_edit.setText("http://alpha.example:443/v1")
        self.assertEqual(dialog._draft().api_key, "")
        self.assertIsNone(dialog._accepted)
        self.assertTrue(dialog._btn_save.isHidden())
        dialog._on_test()
        APP.processEvents()
        self.assertEqual(len(sender.records), 1, "不同协议不应沿用旧绑定")


class RoundTripTests(_TempAppDir):
    def test_official_proxy_custom_and_local_survive_reload(self):
        cases = [
            {
                "name": "official",
                "settings": AiSettings(
                    provider_id="deepseek", base_url=DEEPSEEK_BASE,
                    model=DEEPSEEK_MODEL, api_key="sk-deepseek-example"),
                "away": "moonshot",
                "expected": ("deepseek", DEEPSEEK_BASE, DEEPSEEK_MODEL,
                             "sk-deepseek-example"),
            },
            {
                "name": "proxy",
                "settings": AiSettings(
                    provider_id="deepseek", base_url="https://proxy.example/v1",
                    model="deepseek-chat", api_key="sk-proxy-example"),
                "away": "moonshot",
                "expected": ("deepseek", "https://proxy.example/v1",
                             "deepseek-chat", "sk-proxy-example"),
            },
            {
                "name": "custom",
                "settings": AiSettings(
                    provider_id="custom", base_url="http://127.0.0.1:9/v1",
                    model="proxy-model", api_key="sk-custom-example"),
                "away": "deepseek",
                "expected": ("custom", "http://127.0.0.1:9/v1",
                             "proxy-model", "sk-custom-example"),
            },
            {
                "name": "local",
                "settings": AiSettings(
                    provider_id="ollama", base_url="http://127.0.0.1:11434/v1",
                    model="llama3.2"),
                "away": "deepseek",
                "expected": ("ollama", "http://127.0.0.1:11434/v1",
                             "llama3.2", ""),
            },
        ]
        for case in cases:
            with self.subTest(case=case["name"]):
                dialog = _dialog(case["settings"])
                self.addCleanup(dialog.reject)
                dialog.provider_combo.setCurrentIndex(
                    dialog.provider_combo.findData(case["away"]))
                self.assertEqual(dialog._draft().provider_id, case["away"])
                if case["expected"][3]:
                    self.assertNotEqual(dialog._draft().api_key,
                                        case["expected"][3])
                dialog.provider_combo.setCurrentIndex(
                    dialog.provider_combo.findData(case["settings"].provider_id))
                draft = dialog._draft()
                self.assertEqual(
                    (draft.provider_id, draft.base_url, draft.model, draft.api_key),
                    case["expected"])
                _save_accepted(dialog)
                self.assertEqual(dialog.result(), 1)
                loaded = load_settings()
                self.assertEqual(
                    (loaded.provider_id, loaded.base_url, loaded.model,
                     loaded.api_key), case["expected"])
                self.assertFalse(loaded.enabled)
                self.assertTrue(loaded.ready())
                self.assertFalse(self.read_config()["enabled"])

                reopened = _dialog(loaded)
                self.addCleanup(reopened.reject)
                again = reopened._draft()
                self.assertEqual(
                    (again.provider_id, again.base_url, again.model,
                     again.api_key), case["expected"])
                self.assertEqual(reopened.provider_combo.currentData(),
                                 case["expected"][0])


class FirstSelectionTests(_TempAppDir):
    def test_first_preset_fills_default_then_clear_stays_empty(self):
        dialog = _dialog(AiSettings(
            provider_id="custom", base_url="", model="", api_key=""))
        self.addCleanup(dialog.reject)
        dialog.provider_combo.setCurrentIndex(
            dialog.provider_combo.findData("moonshot"))
        self.assertEqual(dialog.base_url_edit.text(),
                         get_provider("moonshot").base_url)
        self.assertEqual(dialog.model_edit.text(), get_provider("moonshot").model)
        self.assertEqual(dialog._draft().api_key, "")

        dialog.provider_combo.setCurrentIndex(
            dialog.provider_combo.findData("deepseek"))
        self.assertEqual(dialog.base_url_edit.text(), DEEPSEEK_BASE)
        self.assertEqual(dialog.model_edit.text(), DEEPSEEK_MODEL)

        dialog.base_url_edit.clear()
        self.assertEqual(dialog._draft().base_url, "")
        self.assertFalse(dialog._draft().ready())
        dialog.provider_combo.setCurrentIndex(
            dialog.provider_combo.findData("moonshot"))
        dialog.provider_combo.setCurrentIndex(
            dialog.provider_combo.findData("deepseek"))
        self.assertEqual(dialog.base_url_edit.text(), "")
        self.assertEqual(dialog._draft().base_url, "")
        self.assertFalse(dialog.btn_test.isEnabled())


class LateProbeTests(_TempAppDir):
    def _dialog(self) -> AiSettingsDialog:
        dialog = _dialog(AiSettings(
            provider_id="custom",
            base_url="https://alpha.example/v1",
            model="alpha-model",
            api_key="sk-alpha-example",
        ))
        self.addCleanup(dialog.reject)
        return dialog

    def test_late_success_cannot_override_newer_result(self):
        dialog = self._dialog()
        dialog._probe_token += 1
        token1 = dialog._probe_token
        stamp1 = dialog._stamp()
        dialog._on_probe_done(token1, stamp1, True, "好")
        self.assertEqual(dialog._accepted, stamp1)
        self.assertFalse(dialog._btn_save.isHidden())

        dialog._probe_token += 1
        token2 = dialog._probe_token
        stamp2 = dialog._stamp()
        dialog._on_probe_done(token2, stamp2, False, "新的测试失败")
        self.assertIsNone(dialog._accepted)
        self.assertTrue(dialog._btn_save.isHidden())
        self.assertIn("新的测试失败", dialog.status.text())

        dialog._on_probe_done(token1, stamp1, True, "好")
        self.assertIsNone(dialog._accepted)
        self.assertTrue(dialog._btn_save.isHidden())
        self.assertIn("新的测试失败", dialog.status.text())
        self.assertNotIn("密钥可用", dialog.status.text())
        self.assertTrue(dialog.btn_test.isEnabled(),
                        "迟到的旧结果不能把测试按钮永久禁用")

        dialog._probe_token += 1
        token3 = dialog._probe_token
        stamp3 = dialog._stamp()
        dialog.key_edit.setText("sk-alpha-changed")
        dialog._on_probe_done(token3, stamp3, True, "好")
        self.assertIsNone(dialog._accepted)
        self.assertTrue(dialog._btn_save.isHidden())
        self.assertNotIn("密钥可用", dialog.status.text())

    def test_cancel_and_window_close_reject_late_success(self):
        release = threading.Event()
        sender = _SimulatedSender(release=release)
        _install_sender(self, sender)
        dialog = self._dialog()
        dialog._on_test()
        self.assertTrue(sender.started.wait(3))
        dialog.reject()
        release.set()
        _wait_probe(dialog)
        self.assertIsNone(dialog._accepted)
        self.assertTrue(dialog._btn_save.isHidden())
        self.assertNotIn("密钥可用", dialog.status.text())
        self.assertEqual(len(sender.records), 1)

        release2 = threading.Event()
        sender2 = _SimulatedSender(release=release2)
        _install_sender(self, sender2)
        dialog2 = self._dialog()
        dialog2._on_test()
        self.assertTrue(sender2.started.wait(3))
        dialog2.close()
        release2.set()
        _wait_probe(dialog2)
        self.assertIsNone(dialog2._accepted)
        self.assertTrue(dialog2._btn_save.isHidden())
        self.assertNotIn("密钥可用", dialog2.status.text())
        self.assertEqual(len(sender2.records), 1)


class LegacyConfigTests(_TempAppDir):
    def test_old_config_with_clear_binding_still_usable(self):
        cases = [
            {
                "name": "missing-provider-official",
                "payload": {
                    "base_url": DEEPSEEK_BASE,
                    "model": "deepseek-chat",
                    "api_key": "sk-legacy-official",
                    "enabled": True,
                },
                "expected": ("deepseek", DEEPSEEK_BASE,
                             DEEPSEEK_MODEL, "sk-legacy-official"),
                "binding": "deepseek|https://api.deepseek.com:443/v1",
            },
            {
                "name": "explicit-proxy",
                "payload": {
                    "provider_id": "deepseek",
                    "base_url": "https://proxy.example/v1",
                    "model": "deepseek-chat",
                    "api_key": "sk-legacy-proxy",
                    "enabled": True,
                },
                "expected": ("deepseek", "https://proxy.example/v1",
                             "deepseek-chat", "sk-legacy-proxy"),
                "binding": "deepseek|https://proxy.example:443/v1",
            },
            {
                "name": "custom",
                "payload": {
                    "provider_id": "custom",
                    "base_url": "http://127.0.0.1:9/v1",
                    "model": "proxy-model",
                    "api_key": "sk-legacy-custom",
                    "enabled": True,
                },
                "expected": ("custom", "http://127.0.0.1:9/v1",
                             "proxy-model", "sk-legacy-custom"),
                "binding": "custom|http://127.0.0.1:9/v1",
            },
            {
                "name": "local",
                "payload": {
                    "provider_id": "ollama",
                    "base_url": "http://127.0.0.1:11434/v1",
                    "model": "llama3.2",
                    "enabled": True,
                },
                "expected": ("ollama", "http://127.0.0.1:11434/v1",
                             "llama3.2", ""),
                "binding": "ollama|http://127.0.0.1:11434/v1",
            },
        ]
        for case in cases:
            with self.subTest(case=case["name"]):
                self.write_config(case["payload"])
                loaded = load_settings()
                self.assertEqual(
                    (loaded.provider_id, loaded.base_url, loaded.model,
                     loaded.api_key), case["expected"])
                self.assertTrue(loaded.ready())
                self.assertTrue(loaded.enabled)
                save_settings(loaded)
                saved = self.read_config()
                self.assertEqual(saved.get("binding_id"), case["binding"])
                reloaded = load_settings()
                self.assertTrue(reloaded.ready())
                self.assertEqual(
                    (reloaded.provider_id, reloaded.base_url, reloaded.model,
                     reloaded.api_key), case["expected"])

    def test_corrupt_or_ambiguous_config_is_disabled_and_preserved(self):
        self.write_config("{")
        broken = load_settings()
        self.assertFalse(broken.ready())
        self.assertFalse(broken.enabled)
        sender = _SimulatedSender()
        _install_sender(self, sender)
        with self.assertRaises(AiStop):
            probe_settings(broken, timeout=1)
        self.assertEqual(sender.records, [])

        self.write_config({
            "provider_id": "deepseek",
            "api_key": "sk-no-address",
            "enabled": True,
        })
        ambiguous = load_settings()
        self.assertEqual(ambiguous.base_url, "")
        self.assertEqual(ambiguous.api_key, "sk-no-address")
        self.assertFalse(ambiguous.ready())
        self.assertFalse(ambiguous.enabled)
        self.assertFalse(getattr(ambiguous, "binding_ok", True))
        save_settings(ambiguous)
        again = load_settings()
        self.assertEqual(again.base_url, "")
        self.assertFalse(again.ready())
        self.assertFalse(again.enabled)
        dialog = _dialog(again)
        self.addCleanup(dialog.reject)
        self.assertFalse(dialog.base_url_edit.isHidden(), "应允许用户修复地址")
        self.assertIn("核对", dialog.migrate_note.text())

        self.write_config({
            "provider_id": "deepseek",
            "base_url": DEEPSEEK_BASE,
            "model": DEEPSEEK_MODEL,
            "api_key": "sk-mismatch",
            "enabled": True,
            "binding_id": "deepseek|https://proxy.example:443/v1",
        })
        mismatch = load_settings()
        self.assertEqual(mismatch.base_url, DEEPSEEK_BASE)
        self.assertEqual(mismatch.api_key, "sk-mismatch")
        self.assertFalse(mismatch.ready())
        self.assertFalse(mismatch.enabled)
        self.assertFalse(mismatch.binding_ok)
        before = self.read_config()
        save_settings(mismatch)
        after = self.read_config()
        self.assertEqual(after["binding_id"], before["binding_id"])
        self.assertFalse(load_settings().ready())
        sender.records.clear()
        with self.assertRaises(AiStop):
            probe_settings(mismatch, timeout=1)
        self.assertEqual(sender.records, [])

        self.write_config({
            "provider_id": "custom",
            "base_url": "https://proxy.example/v1?target=elsewhere",
            "model": "proxy-model",
            "api_key": "sk-invalid-url",
            "enabled": True,
        })
        invalid = load_settings()
        self.assertEqual(invalid.base_url,
                         "https://proxy.example/v1?target=elsewhere")
        self.assertEqual(invalid.api_key, "sk-invalid-url")
        self.assertFalse(invalid.ready())
        self.assertFalse(invalid.enabled)
        sender.records.clear()
        with self.assertRaises(AiStop):
            probe_settings(invalid, timeout=1)
        self.assertEqual(sender.records, [])


class BindingFailClosedTests(_TempAppDir):
    def _load_versioned(self, **overrides):
        payload = {
            "config_version": 2,
            "provider_id": "deepseek",
            "base_url": "https://configuration-fixture.invalid/v1",
            "model": "fixture-model",
            "api_key": "sk-deepseek-fixture",
            "enabled": True,
        }
        payload.update(overrides)
        self.write_config(payload)
        return load_settings()

    def test_v2_without_binding_is_disabled_and_cannot_send(self):
        loaded = self._load_versioned()
        self.assertFalse(loaded.binding_ok)
        self.assertFalse(loaded.ready())
        self.assertFalse(loaded.enabled)

        sender = _SimulatedSender()
        _install_sender(self, sender)
        with self.assertRaises(AiStop) as caught:
            probe_settings(loaded, timeout=1)
        self.assertEqual(caught.exception.kind, "binding")
        self.assertEqual(sender.records, [], "缺少绑定的 v2 配置不能发出请求")

        # 普通保存不能把“缺少绑定”悄悄补成一个可用配置。
        save_settings(loaded)
        again = load_settings()
        self.assertFalse(again.binding_ok)
        self.assertFalse(again.ready())
        self.assertFalse(again.enabled)

        dialog = _dialog(loaded)
        self.addCleanup(dialog.reject)
        self.assertEqual(dialog.key_edit.text(), "", "修复表单不该带回旧密钥")
        self.assertFalse(dialog.btn_test.isEnabled())
        self.assertFalse(dialog._btn_save.isVisible())

    def test_binding_mismatch_repair_form_requires_a_new_key(self):
        expected = endpoint_binding(
            "deepseek", "https://configuration-fixture.invalid/v1")
        loaded = self._load_versioned(
            binding_id=expected,
            base_url="https://alternate-fixture.invalid/v1",
        )
        self.assertFalse(loaded.binding_ok)
        self.assertEqual(loaded.api_key, "sk-deepseek-fixture")

        dialog = _dialog(loaded)
        self.addCleanup(dialog.reject)
        self.assertEqual(dialog.base_url_edit.text(),
                         "https://alternate-fixture.invalid/v1")
        self.assertEqual(dialog.key_edit.text(), "")
        self.assertFalse(dialog.btn_test.isEnabled())
        self.assertFalse(dialog._draft().ready())

    def test_request_layer_rejects_a_stale_binding(self):
        settings = AiSettings(
            provider_id="custom",
            base_url="https://alpha.example/v1",
            model="fixture-model",
            api_key="sk-alpha-fixture",
            enabled=True,
        )
        settings.binding_id = "custom|https://beta.example:443/v1"

        sender = _SimulatedSender()
        _install_sender(self, sender)
        with self.assertRaises(AiStop) as caught:
            chat_completion(
                settings, [{"role": "user", "content": "你好"}], timeout=1)
        self.assertEqual(caught.exception.kind, "binding")
        self.assertEqual(sender.records, [], "绑定不符时请求层必须停发")


class DetectBindingTests(_TempAppDir):
    def test_detection_that_changes_endpoint_waits_for_confirmation(self):
        settings = AiSettings(
            provider_id="openrouter",
            base_url="https://proxy.example/v1",
            model="proxy-model",
            api_key="sk-or-v1-fixture",
        )
        dialog = _dialog(settings)
        self.addCleanup(dialog.reject)
        old = dialog._draft()

        with patch(
                "ai_settings_dialog.QMessageBox.question",
                return_value=QMessageBox.StandardButton.No) as confirmation:
            dialog._on_detect()
        self.assertTrue(confirmation.called, "改绑前必须先问一次")
        unchanged = dialog._draft()
        self.assertEqual(unchanged.base_url, old.base_url)
        self.assertEqual(unchanged.api_key, old.api_key)

        with patch(
                "ai_settings_dialog.QMessageBox.question",
                return_value=QMessageBox.StandardButton.Yes):
            dialog._on_detect()
        moved = dialog._draft()
        self.assertEqual(moved.base_url, get_provider("openrouter").base_url)
        self.assertEqual(moved.api_key, old.api_key)
        self.assertIsNone(dialog._accepted)
        self.assertTrue(dialog._btn_save.isHidden())


class RedirectTests(_TempAppDir):
    def test_redirect_is_not_followed_with_credentials(self):
        target_hits: list[str] = []

        class TargetHandler(BaseHTTPRequestHandler):
            def do_POST(self):
                target_hits.append(self.headers.get("Authorization") or "")
                self.send_response(200)
                self.end_headers()
                self.wfile.write(
                    '{"choices":[{"message":{"content":"好"}}]}'.encode("utf-8"))

            def log_message(self, *_args):
                return None

        target = ThreadingHTTPServer(("127.0.0.1", 0), TargetHandler)
        target_thread = threading.Thread(
            target=target.serve_forever, daemon=True)
        target_thread.start()
        self.addCleanup(target.server_close)
        self.addCleanup(target.shutdown)
        target_url = (
            f"http://127.0.0.1:{target.server_address[1]}/collect")

        source_hits: list[str] = []

        class SourceHandler(BaseHTTPRequestHandler):
            def do_POST(self):
                source_hits.append(self.headers.get("Authorization") or "")
                self.send_response(307)
                self.send_header("Location", target_url)
                self.send_header("Content-Length", "0")
                self.end_headers()

            def log_message(self, *_args):
                return None

        source = ThreadingHTTPServer(("127.0.0.1", 0), SourceHandler)
        source_thread = threading.Thread(
            target=source.serve_forever, daemon=True)
        source_thread.start()
        self.addCleanup(source.server_close)
        self.addCleanup(source.shutdown)
        source_base = f"http://127.0.0.1:{source.server_address[1]}/v1"

        settings = AiSettings(
            provider_id="custom",
            base_url=source_base,
            model="fixture-model",
            api_key="sk-redirect-fixture",
            enabled=True,
        )
        with self.assertRaises(AiStop) as caught:
            probe_settings(settings, timeout=5)
        self.assertEqual(caught.exception.kind, "redirect")
        self.assertEqual(len(source_hits), 1)
        self.assertEqual(target_hits, [], "跳转目标不能收到这次请求和凭据")


class CorruptLocalConfigTests(_TempAppDir):
    def test_malformed_ollama_address_does_not_block_startup(self):
        self.write_config({
            "config_version": 2,
            "provider_id": "ollama",
            "base_url": "http://[::1",
            "model": "fixture-local",
            "api_key": "",
            "enabled": True,
            "binding_id": "",
        })
        loaded = load_settings()
        self.assertFalse(loaded.binding_ok)
        self.assertFalse(loaded.ready())
        self.assertFalse(loaded.enabled)

    def test_corrupt_or_non_dict_config_marks_binding_for_repair(self):
        for payload in ("{", "[]", "null"):
            with self.subTest(payload=payload):
                self.write_config(payload)
                loaded = load_settings()
                self.assertFalse(loaded.binding_ok)
                self.assertFalse(loaded.ready())
                self.assertFalse(loaded.enabled)


class PlainSaveBindingTests(_TempAppDir):
    """普通保存不得把失效绑定重新生成为有效绑定。"""

    def test_stale_binding_ordinary_save_stays_disabled(self):
        settings = AiSettings(
            provider_id="custom",
            base_url="https://alpha.example/v1",
            model="fixture-model",
            api_key="sk-alpha-fixture",
            enabled=True,
        )
        settings.base_url = "https://beta.example/v1"
        self.assertFalse(settings.ready(), "改址后旧绑定应已失效")

        save_settings(settings)
        reloaded = load_settings()
        self.assertEqual(reloaded.base_url, "https://beta.example/v1")
        self.assertFalse(reloaded.binding_ok)
        self.assertFalse(reloaded.ready())
        self.assertFalse(reloaded.enabled)

        sender = _SimulatedSender()
        _install_sender(self, sender)
        with self.assertRaises(AiStop):
            probe_settings(reloaded, timeout=1)
        self.assertEqual(sender.records, [])

    def test_explicitly_blocked_save_stays_blocked_after_reopen(self):
        settings = AiSettings(
            provider_id="custom",
            base_url="https://alpha.example/v1",
            model="fixture-model",
            api_key="sk-alpha-fixture",
            enabled=True,
        )
        settings.binding_ok = False
        self.assertFalse(settings.ready())

        save_settings(settings)
        reloaded = load_settings()
        self.assertFalse(reloaded.binding_ok)
        self.assertFalse(reloaded.ready())
        self.assertFalse(reloaded.enabled)

    def test_missing_binding_id_ordinary_save_stays_blocked(self):
        settings = AiSettings(
            provider_id="custom",
            base_url="https://alpha.example/v1",
            model="fixture-model",
            api_key="sk-alpha-fixture",
            enabled=True,
        )
        settings.binding_id = ""
        save_settings(settings)
        reloaded = load_settings()
        self.assertFalse(reloaded.binding_ok)
        self.assertFalse(reloaded.ready())
        self.assertFalse(reloaded.enabled)

    def test_verified_save_still_round_trips(self):
        # 设置窗口测试通过后显式写入的绑定，普通保存应原样持久化。
        settings = AiSettings(
            provider_id="custom",
            base_url="https://alpha.example/v1",
            model="fixture-model",
            api_key="sk-alpha-fixture",
            enabled=True,
        )
        save_settings(settings)
        reloaded = load_settings()
        self.assertTrue(reloaded.binding_ok)
        self.assertTrue(reloaded.ready())
        self.assertTrue(reloaded.enabled)

    def test_preset_helper_does_not_mint_cloud_binding(self):
        settings = AiSettings(
            provider_id="deepseek",
            base_url=DEEPSEEK_BASE,
            model=DEEPSEEK_MODEL,
            api_key="sk-deepseek-fixture",
            enabled=True,
        )
        apply_provider_defaults(settings, "openai")
        self.assertEqual(settings.provider_id, "openai")
        self.assertFalse(settings.binding_ok)
        self.assertFalse(settings.ready())
        save_settings(settings)
        reloaded = load_settings()
        self.assertFalse(reloaded.ready())
        self.assertFalse(reloaded.enabled)

    def test_preset_helper_to_local_clears_cloud_key(self):
        settings = AiSettings(
            provider_id="deepseek",
            base_url=DEEPSEEK_BASE,
            model=DEEPSEEK_MODEL,
            api_key="sk-deepseek-fixture",
            enabled=True,
        )
        apply_provider_defaults(settings, "ollama")
        self.assertEqual(settings.api_key, "")
        self.assertTrue(settings.ready())
        save_settings(settings)
        reloaded = load_settings()
        self.assertEqual(reloaded.api_key, "")
        self.assertTrue(reloaded.ready())

    def test_use_local_creates_credential_free_config(self):
        from types import SimpleNamespace

        from local_model_dialog import LocalModelDialog

        cloud = AiSettings(
            provider_id="deepseek",
            base_url=DEEPSEEK_BASE,
            model=DEEPSEEK_MODEL,
            api_key="sk-cloud-must-not-leak",
            enabled=True,
        )
        dialog = LocalModelDialog(cloud)
        self.addCleanup(dialog.reject)
        dialog._rec = SimpleNamespace(
            candidate=SimpleNamespace(tag="qwen3:1.7b"))
        dialog.btn_use.setEnabled(True)
        dialog.use_local()
        saved = self.read_config()
        self.assertEqual(saved["provider_id"], "ollama")
        self.assertEqual(saved["api_key"], "")
        self.assertNotIn("sk-cloud-must-not-leak", json.dumps(saved))
        reloaded = load_settings()
        self.assertEqual(reloaded.api_key, "")
        self.assertTrue(reloaded.ready())


class SharedEndpointParseTests(_TempAppDir):
    def test_request_url_comes_from_parsed_endpoint(self):
        sender = _SimulatedSender()
        _install_sender(self, sender)
        settings = AiSettings(
            provider_id="custom",
            base_url="https://ALPHA.example:443/v1/",
            model="fixture-model",
            api_key="sk-alpha-fixture",
            enabled=True,
        )
        self.assertEqual(
            probe_settings(settings, timeout=3), "好")
        self.assertEqual(len(sender.records), 1)
        self.assertEqual(sender.records[0]["url"],
                         "https://alpha.example/v1/chat/completions")

    def test_root_path_request_has_no_double_slash(self):
        sender = _SimulatedSender()
        _install_sender(self, sender)
        settings = AiSettings(
            provider_id="custom",
            base_url="https://alpha.example",
            model="fixture-model",
            api_key="sk-alpha-fixture",
            enabled=True,
        )
        probe_settings(settings, timeout=3)
        self.assertEqual(sender.records[0]["url"],
                         "https://alpha.example/chat/completions")

    def test_userinfo_query_and_fragment_are_refused_before_sending(self):
        sender = _SimulatedSender()
        _install_sender(self, sender)
        for url in (
            "https://user:secret@alpha.example/v1",
            "https://alpha.example/v1?target=elsewhere",
            "https://alpha.example/v1#part",
            "https://alpha.example:99999/v1",
        ):
            with self.subTest(url=url):
                self.assertIsNone(parse_endpoint(url))
                settings = AiSettings(
                    provider_id="custom",
                    base_url=url,
                    model="fixture-model",
                    api_key="sk-alpha-fixture",
                    enabled=True,
                )
                with self.assertRaises(AiStop) as caught:
                    probe_settings(settings, timeout=1)
                self.assertEqual(caught.exception.kind, "binding")
        self.assertEqual(sender.records, [])

    def test_binding_and_identity_share_parse_result(self):
        endpoint = parse_endpoint("https://ALPHA.example:443/v1/")
        self.assertIsNotNone(endpoint)
        self.assertEqual(endpoint.identity,
                         endpoint_identity("https://alpha.example/v1"))
        self.assertEqual(endpoint.request_base, "https://alpha.example/v1")


class CorruptConfigPreserveTests(_TempAppDir):
    def test_non_utf8_config_loads_as_disabled_without_raising(self):
        self.write_bytes(b"\xff\xfe\x00not-json")
        loaded = load_settings()
        self.assertFalse(loaded.binding_ok)
        self.assertFalse(loaded.ready())
        self.assertFalse(loaded.enabled)

    def test_invalid_version_values_are_blocked(self):
        base = {
            "provider_id": "deepseek",
            "base_url": "https://proxy.example/v1",
            "model": "fixture-model",
            "api_key": "sk-fixture",
            "enabled": True,
            "binding_id": endpoint_binding(
                "deepseek", "https://proxy.example/v1"),
        }
        for version in ("x", 0, 3, 2.5, True, None):
            with self.subTest(version=version):
                self.write_config(dict(base, config_version=version))
                loaded = load_settings()
                self.assertFalse(loaded.binding_ok)
                self.assertFalse(loaded.ready())
                self.assertFalse(loaded.enabled)

        # sanity: 版本 2 且绑定正确仍可用
        self.write_config(dict(base, config_version=2))
        self.assertTrue(load_settings().ready())

    def test_non_string_fields_are_blocked(self):
        base = {
            "config_version": 2,
            "provider_id": "deepseek",
            "base_url": "https://proxy.example/v1",
            "model": "fixture-model",
            "api_key": "sk-fixture",
            "enabled": True,
            "binding_id": endpoint_binding(
                "deepseek", "https://proxy.example/v1"),
        }
        for field, value in (
            ("api_key", 12345),
            ("base_url", ["https://proxy.example/v1"]),
            ("model", {"name": "x"}),
            ("provider_id", 7),
            ("binding_id", 42),
            ("enabled", "yes"),
        ):
            with self.subTest(field=field):
                payload = dict(base)
                payload[field] = value
                self.write_config(payload)
                loaded = load_settings()
                self.assertFalse(loaded.binding_ok)
                self.assertFalse(loaded.ready())
                self.assertFalse(loaded.enabled)

    def test_v2_blank_local_address_stays_blank_and_disabled(self):
        self.write_config({
            "config_version": 2,
            "provider_id": "ollama",
            "base_url": "",
            "model": "fixture-local",
            "api_key": "",
            "enabled": True,
            "binding_id": "ollama|http://127.0.0.1:11434/v1",
        })
        loaded = load_settings()
        self.assertEqual(loaded.base_url, "")
        self.assertFalse(loaded.binding_ok)
        self.assertFalse(loaded.ready())
        self.assertFalse(loaded.enabled)

    def test_cancelled_repair_does_not_overwrite_corrupt_file(self):
        from PySide6.QtWidgets import QDialog

        import main as main_module

        original = b"\xff\xfe corrupt fixture \x80\x81"
        self.write_bytes(original)
        window = main_module.MainWindow()
        self.addCleanup(window.close)
        self.assertFalse(window._ai_settings.ready())

        save_calls: list[int] = []
        original_persist = main_module.MainWindow._persist_ai_settings

        def counting_persist(self_window):
            save_calls.append(1)
            return original_persist(self_window)

        # 走真实开关逻辑：对话框 exec 返回“取消”，修复未确认。
        with patch.object(
                AiSettingsDialog, "exec",
                return_value=QDialog.DialogCode.Rejected), \
                patch.object(
                    main_module.MainWindow, "_persist_ai_settings",
                    counting_persist):
            window.ai_check.blockSignals(True)
            window.ai_check.setChecked(True)
            window.ai_check.blockSignals(False)
            window._on_ai_toggled()
        self.assertEqual(save_calls, [], "取消修复不应调用保存")
        self.assertEqual(self.read_bytes(), original, "原件应逐字节保留")
        self.assertFalse(window.ai_check.isChecked())
        self.assertFalse(window._ai_settings.enabled)


class ClearedAddressVisibilityTests(_TempAppDir):
    def test_cleared_proxy_field_stays_visible_after_switch_round_trip(self):
        self.write_config({
            "provider_id": "deepseek",
            "base_url": "https://proxy.example/v1",
            "model": "deepseek-chat",
            "api_key": "sk-proxy-fixture",
            "enabled": False,
        })
        dialog = _dialog(load_settings())
        self.addCleanup(dialog.reject)
        self.assertTrue(dialog.base_url_edit.isVisible())

        dialog.base_url_edit.clear()
        self.assertEqual(dialog._draft().base_url, "")
        self.assertFalse(dialog.btn_test.isEnabled())

        dialog.provider_combo.setCurrentIndex(
            dialog.provider_combo.findData("moonshot"))
        dialog.provider_combo.setCurrentIndex(
            dialog.provider_combo.findData("deepseek"))
        self.assertEqual(dialog.base_url_edit.text(), "")
        self.assertTrue(
            dialog.base_url_edit.isVisible(),
            "清空的代理地址切回后应留在界面上可直接重填")
        self.assertTrue(dialog.model_edit.isVisible())
        self.assertFalse(dialog.btn_test.isEnabled())

        # 直接重填即可恢复，不需要别的入口。
        dialog.base_url_edit.setText("https://proxy.example/v1")
        dialog.key_edit.setText("sk-proxy-fixture")
        self.assertTrue(dialog._draft().ready())

    def test_cleared_local_address_stays_empty_visible_and_editable(self):
        dialog = _dialog(AiSettings(
            provider_id="ollama",
            base_url="http://127.0.0.1:11434/v1",
            model="llama3.2",
        ))
        self.addCleanup(dialog.reject)
        self.assertTrue(dialog._draft().ready())

        dialog.base_url_edit.clear()
        draft = dialog._draft()
        self.assertEqual(draft.base_url, "")
        self.assertFalse(draft.ready())
        self.assertFalse(dialog.btn_test.isEnabled())
        self.assertTrue(dialog.base_url_edit.isVisible(),
                        "清空的当下输入框就应亮出来可重填")

        dialog.provider_combo.setCurrentIndex(
            dialog.provider_combo.findData("deepseek"))
        dialog.provider_combo.setCurrentIndex(
            dialog.provider_combo.findData("ollama"))
        self.assertEqual(dialog.base_url_edit.text(), "")
        self.assertTrue(dialog.base_url_edit.isVisible())
        self.assertFalse(dialog._draft().ready())

        save_settings(dialog._draft())
        reloaded = load_settings()
        self.assertEqual(reloaded.base_url, "")
        self.assertFalse(reloaded.ready())
        self.assertFalse(reloaded.enabled)

        # 重填回环地址即可恢复就绪（表单保持可编辑）。
        dialog.base_url_edit.setText("http://127.0.0.1:11434/v1")
        self.assertTrue(dialog._draft().ready())

    def test_late_result_restores_test_button_when_no_newer_probe(self):
        dialog = _dialog(AiSettings(
            provider_id="custom",
            base_url="https://alpha.example/v1",
            model="alpha-model",
            api_key="sk-alpha-fixture",
        ))
        self.addCleanup(dialog.reject)
        dialog._probe_token += 1
        stale_token = dialog._probe_token
        stamp = dialog._stamp()
        # 编辑使该轮失效（token 递增），旧回包迟到时应恢复按钮但不接受结果。
        dialog.base_url_edit.setText("https://beta.example/v1")
        dialog.key_edit.setText("sk-beta-fixture")
        self.assertTrue(dialog._draft().ready())
        dialog.btn_test.setEnabled(False)
        dialog._on_probe_done(stale_token, stamp, True, "好")
        self.assertIsNone(dialog._accepted)
        self.assertTrue(dialog.btn_test.isEnabled(),
                        "没有更新的测试在跑时，迟到回包应恢复测试按钮")


if __name__ == "__main__":
    unittest.main()
