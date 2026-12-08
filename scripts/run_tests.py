#!/usr/bin/env python3
"""归档盒测试入口（跨平台）：一条命令、一个退出码。

    python scripts/run_tests.py             日常回归（跳过慢测，单文件超时 120s）
    python scripts/run_tests.py --slow      发版前（含 10k/50k 索引规模测试，超时 900s）
    python scripts/run_tests.py -k preview  只跑文件名含 preview 的模块
    python scripts/run_tests.py --python /path/to/python

Windows、macOS、Linux 用同一份逻辑；macOS/Linux 的 scripts/test.sh 只是它的薄封装。
每个测试文件都在独立子进程里跑：一个文件崩了/卡住不会拖死整轮，
也不会把 tempfile 之类的进程级状态泄漏给下一个文件。
"""

from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SRC = ROOT / "归档盒源码"
LOG_DIR = ROOT / ".tmp" / "test-logs"
TESTS = SRC / "tests"
IS_WINDOWS = os.name == "nt"


def pick_python(explicit: str | None) -> Path:
    if explicit:
        return Path(explicit)
    env = os.environ.get("PYTHON", "").strip()
    if env:
        return Path(env)
    candidates = [
        SRC / ".venv" / ("Scripts/python.exe" if IS_WINDOWS else "bin/python"),
        ROOT / ".venv" / ("Scripts/python.exe" if IS_WINDOWS else "bin/python"),
    ]
    for cand in candidates:
        if cand.exists():
            return cand
    return Path(sys.executable)


def main(argv: list[str]) -> int:
    # 输出被重定向到文件/CI 时保持按行刷新，便于看进度
    try:
        sys.stdout.reconfigure(line_buffering=True)
    except (AttributeError, ValueError):
        pass

    parser = argparse.ArgumentParser(
        prog="run_tests.py",
        description="逐文件跑 unittest；全部通过才返回 0。",
    )
    parser.add_argument("--slow", action="store_true",
                        help="含慢测（10k/50k 索引），单文件超时放宽到 900s")
    parser.add_argument("-k", dest="filter", default="",
                        help="只跑文件名含该串的测试模块")
    parser.add_argument("--python", dest="python", default=None,
                        help="指定解释器（默认 .venv 或当前解释器）")
    args = parser.parse_args(argv)

    python = pick_python(args.python)
    try:
        probe = subprocess.run(
            [str(python), "-c", "import PySide6"],
            capture_output=True, text=True, timeout=120,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        print(f"解释器不可用：{python}（{exc}）", file=sys.stderr)
        return 2
    if probe.returncode != 0:
        print(f"当前解释器不可用（缺 PySide6）：{python}", file=sys.stderr)
        print("指定解释器：python scripts/run_tests.py --python /path/to/python",
              file=sys.stderr)
        return 2

    files = sorted(TESTS.glob("test_*.py"))
    if args.filter:
        files = [f for f in files if args.filter in f.stem]
    if not files:
        print("没有匹配的测试文件。", file=sys.stderr)
        return 2

    log_dir = Path(tempfile.mkdtemp(prefix="archivebox-test-logs-"))
    env = os.environ.copy()
    env["QT_QPA_PLATFORM"] = env.get("QT_QPA_PLATFORM") or "offscreen"
    env["ARCHIVEBOX_LOG_DIR"] = str(log_dir)
    env["PYTHONPATH"] = str(SRC) + (
        os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else "")
    env["PYTHONIOENCODING"] = "utf-8"
    env["PYTHONUTF8"] = "1"
    if args.slow:
        env["ARCHIVEBOX_SLOW"] = "1"
        timeout = 900
    else:
        env.pop("ARCHIVEBOX_SLOW", None)
        timeout = 120

    LOG_DIR.mkdir(parents=True, exist_ok=True)
    passed = failed = empty = total = 0
    failed_names: list[str] = []
    empty_names: list[str] = []

    try:
        for path in files:
            name = path.stem
            try:
                proc = subprocess.run(
                    [str(python), "-m", "unittest", f"tests.{name}"],
                    cwd=str(SRC), env=env, capture_output=True,
                    text=True, encoding="utf-8", errors="replace",
                    timeout=timeout,
                )
                output = (proc.stdout or "") + (proc.stderr or "")
                code = proc.returncode
            except subprocess.TimeoutExpired as exc:
                output = ((exc.stdout or "") if isinstance(exc.stdout, str) else "")
                output += "\n[超时] 该文件超过 %ss 未结束，已终止。\n" % timeout
                code = 124

            count = 0
            for line in output.splitlines():
                if line.startswith("Ran ") and " test" in line:
                    head = line[4:].split(" ", 1)[0]
                    if head.isdigit():
                        count = int(head)
            total += count

            if count == 0 and "NO TESTS RAN" in output:
                empty += 1
                empty_names.append(name)
            elif code != 0:
                failed += 1
                failed_names.append(name)
                print(f"FAIL  {name}  (exit {code}, {count} 个用例)")
                # 完整输出落盘，CI 上把 .tmp/test-logs 作为 artifact 上传，
                # 否则末 18 行经常把真正失败的那一项截掉（v15 就是这样丢的）。
                log_path = LOG_DIR / f"{name}.log"
                log_path.write_text(output, encoding="utf-8")
                print(f"      完整输出：{log_path}")
                for line in output.splitlines()[-60:]:
                    print("      " + line)
            elif count == 0:
                empty += 1
                empty_names.append(name)
            else:
                passed += 1
                print(f"ok    {name:<44} {count}")
    finally:
        shutil.rmtree(log_dir, ignore_errors=True)

    print("─" * 62)
    print(f"文件：通过 {passed} ｜ 失败 {failed} ｜ 未接入 {empty}    用例总数 {total}")
    if failed_names:
        print("失败文件：" + " ".join(failed_names))
    if empty_names:
        print("未接入 unittest（跑 0 个用例，待改造）：")
        for name in empty_names:
            print(f"  - {name}")
    return 0 if failed == 0 else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
