"""发版闸门 `打包/check_release.py` 的行为测试。

运行：
  PYTHONPATH=. QT_QPA_PLATFORM=offscreen python -m unittest tests.test_release_gate
"""

from __future__ import annotations

import contextlib
import importlib.util
import io
import os
import sys
import unittest

SRC = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ROOT = os.path.dirname(SRC)
GATE = os.path.join(ROOT, "打包", "check_release.py")


def _load_gate():
    spec = importlib.util.spec_from_file_location("archivebox_check_release", GATE)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _run(gate, version, label, tags="", dirty="", strict=False):
    gate.load_metadata = lambda: (version, label)
    gate.git = lambda *args: tags if args[0] == "tag" else dirty
    argv = ["check_release.py"] + (["--strict"] if strict else [])
    stderr = io.StringIO()
    old_argv = sys.argv
    sys.argv = argv
    try:
        with contextlib.redirect_stderr(stderr):
            code = gate.main()
    finally:
        sys.argv = old_argv
    return code, stderr.getvalue()


class ReleaseGateTests(unittest.TestCase):
    def setUp(self):
        self.gate = _load_gate()

    def test_dev_version_warns_but_passes_without_tag(self):
        code, err = _run(self.gate, "1.8.4-dev", "V1.8.4-dev")
        self.assertEqual(code, 0)
        self.assertIn("开发版", err)

    def test_release_version_requires_matching_tag(self):
        code, err = _run(self.gate, "1.8.4", "V1.8.4", tags="")
        self.assertEqual(code, 1)
        self.assertIn("v1.8.4", err)

    def test_release_version_with_tag_passes(self):
        code, err = _run(self.gate, "1.8.4", "V1.8.4", tags="v1.8.4")
        self.assertEqual(code, 0, err)

    def test_label_must_match_version(self):
        code, err = _run(self.gate, "1.8.4", "V1.8.3", tags="v1.8.4")
        self.assertEqual(code, 1)
        self.assertIn("APP_VERSION_LABEL", err)

    def test_release_version_must_be_three_numbers(self):
        code, err = _run(self.gate, "1.8.4x", "V1.8.4x")
        self.assertEqual(code, 1)
        self.assertIn("三段数字", err)

    def test_strict_rejects_dirty_tree(self):
        code, err = _run(self.gate, "1.8.4-dev", "V1.8.4-dev",
                         dirty=" M main.py", strict=True)
        self.assertEqual(code, 1)
        self.assertIn("未提交改动", err)

    def test_build_scripts_all_call_the_gate(self):
        for name in ("build_mac.sh", "build_windows.sh", "build_windows.ps1"):
            with open(os.path.join(ROOT, "打包", name), encoding="utf-8") as handle:
                self.assertIn("check_release.py", handle.read(), name)


if __name__ == "__main__":
    unittest.main(verbosity=2)
