"""把 tests/ 里的历史「脚本式」测试接进 unittest。

这些文件原来只有直接执行 `python tests/xxx.py` 才会跑：`unittest` 把它们当模块导入后
看不见任何用例，回归时等于不存在。这里用子进程按黑盒方式执行，退出码即结论——
既不改写历史脚本里的 check()/main()，也能让 `python -m unittest` 真正跑到它们。

约定：
- 子进程工作目录固定为 `归档盒源码`，并设置 PYTHONPATH，避免「从仓库根跑就找不到
  scanner/main」这类只在某些入口才复现的问题。
- ARCHIVEBOX_APP_DIR / ARCHIVEBOX_LOG_DIR 指到临时目录，跑测试不碰真实用户数据。
- 脚本自身输出只在该用例失败时才附到断言信息里。
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
import unittest

SRC_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


class LegacyScriptCase(unittest.TestCase):
    """子类只需给出 script（通常是 __file__）。"""

    script = ""
    timeout = 300

    def test_legacy_script(self):
        script = self.script or getattr(sys.modules[self.__class__.__module__], "__file__", "")
        if not os.path.isfile(script):
            self.fail(f"找不到历史脚本：{script}")

        work = tempfile.mkdtemp(prefix="archivebox_legacy_")
        self.addCleanup(shutil.rmtree, work, True)
        env = os.environ.copy()
        env["PYTHONPATH"] = SRC_DIR + (os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else "")
        env.setdefault("QT_QPA_PLATFORM", "offscreen")
        env["ARCHIVEBOX_APP_DIR"] = os.path.join(work, "app")
        env["ARCHIVEBOX_LOG_DIR"] = os.path.join(work, "logs")
        env.setdefault("ARCHIVEBOX_TEST_RESULTS_DIR", os.path.join(work, "results"))

        try:
            proc = subprocess.run(
                [sys.executable, script],
                cwd=SRC_DIR, env=env, timeout=self.timeout,
                capture_output=True, text=True, errors="replace")
        except subprocess.TimeoutExpired:
            self.fail(f"{os.path.basename(script)} 超过 {self.timeout}s 未结束")

        if proc.returncode != 0:
            tail = "\n".join((proc.stdout + proc.stderr).strip().splitlines()[-25:])
            self.fail(
                f"{os.path.basename(script)} 退出码 {proc.returncode}\n"
                f"—— 末尾输出 ——\n{tail}")
