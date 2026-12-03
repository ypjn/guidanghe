"""最近空间记录写入失败时必须快速报错，不能卡住界面线程。

复现（Windows，低完整性进程写 %APPDATA%）：os.open 每次返回 PermissionError，
旧实现的 tempfile.mkstemp 会反复重试，界面长时间无响应。
这里用模拟的 PermissionError 固定同一条路径；只使用临时样例目录。
"""

from __future__ import annotations

import json
import os
import shutil
import sys
import tempfile
import time
import unittest

SRC = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, SRC)

import recent_spaces  # noqa: E402


class RecentSpacesWriteFailTest(unittest.TestCase):
    def setUp(self):
        self.base = tempfile.mkdtemp(prefix="recent_write_fail_")
        self.blocked = os.path.join(self.base, "blocked")
        os.makedirs(self.blocked)
        self.store = os.path.join(self.blocked, recent_spaces.FILENAME)
        self._old_env = os.environ.get(recent_spaces.ENV_OVERRIDE)
        os.environ[recent_spaces.ENV_OVERRIDE] = self.store
        self._real_open = os.open
        self.open_calls = 0

    def tearDown(self):
        os.open = self._real_open
        if self._old_env is None:
            os.environ.pop(recent_spaces.ENV_OVERRIDE, None)
        else:
            os.environ[recent_spaces.ENV_OVERRIDE] = self._old_env
        shutil.rmtree(self.base, ignore_errors=True)

    def _deny_writes_in_blocked_dir(self):
        blocked = os.path.abspath(self.blocked)

        def denied_open(path, flags, *a, **k):
            if os.path.dirname(os.path.abspath(str(path))) == blocked and flags & os.O_CREAT:
                self.open_calls += 1
                raise PermissionError(13, "模拟：目录不可写", str(path))
            return self._real_open(path, flags, *a, **k)

        os.open = denied_open

    def test_write_failure_raises_quickly_and_keeps_old_file(self):
        # 先写一份旧记录（未被拦截时），确认失败写入不会覆盖它。
        recent_spaces.touch(os.path.join(self.base, "旧 样例 目录"))
        with open(self.store, encoding="utf-8") as f:
            before = f.read()

        self._deny_writes_in_blocked_dir()
        started = time.monotonic()
        with self.assertRaises(recent_spaces.RecentSpacesError) as ctx:
            recent_spaces.touch(os.path.join(self.base, "新 样例 目录"))
        elapsed = time.monotonic() - started

        self.assertLess(elapsed, 2.0, f"写入失败耗时过长：{elapsed:.2f}s")
        self.assertLessEqual(self.open_calls, 2, "失败时不应反复重试创建临时文件")
        self.assertIn("无法写入最近空间记录", str(ctx.exception))
        with open(self.store, encoding="utf-8") as f:
            self.assertEqual(f.read(), before)
        leftovers = [n for n in os.listdir(self.blocked) if n.endswith(".tmp")]
        self.assertEqual(leftovers, [])

    def test_normal_write_still_works(self):
        target = os.path.join(self.base, "正常 样例 目录")
        recent_spaces.touch(target)
        with open(self.store, encoding="utf-8") as f:
            data = json.load(f)
        self.assertEqual(len(data["items"]), 1)
        self.assertEqual(recent_spaces._normalize(data["items"][0]["path"]),
                         recent_spaces._normalize(target))


if __name__ == "__main__":
    unittest.main()
