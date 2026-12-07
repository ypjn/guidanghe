"""历史测试脚本的结果文件往哪写。

这些脚本原来把 results_*.json/txt 直接写在 tests/ 里，而其中 9 个是被 git 跟踪的
「证据」文件——每跑一次测试，工作区就多出几处二进制/时间戳 diff，提交时很容易混进
无关改动。现在统一走 ARCHIVEBOX_TEST_RESULTS_DIR（测试运行时指向临时目录），
手工执行时缺省落到仓库的 .tmp/out/results，不再碰源码树。
"""

from __future__ import annotations

import os

_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def results_path(name: str) -> str:
    """返回结果文件的落盘路径，并确保目录存在。"""
    base = os.environ.get("ARCHIVEBOX_TEST_RESULTS_DIR") or os.path.join(
        _REPO_ROOT, ".tmp", "out", "results")
    os.makedirs(base, exist_ok=True)
    return os.path.join(base, name)
