#!/usr/bin/env python3
"""发版闸门：检查版本号、标签与工作区是否自洽。

构建脚本在真正打包前调用这里，避免出现「同一个 1.8.3 有很多只不同的包」。

规则：
- APP_VERSION 必须与 APP_VERSION_LABEL 对上（"1.8.4" ↔ "V1.8.4"）。
- 开发版（版本号带 -dev）只告警，不要求打标签；用来日常构建。
- 正式版（X.Y.Z）必须是三段数字，且当前 HEAD 上要有 v<版本> 标签。
- --strict 时还要求工作区干净（构建脚本都会带）。

用法：
    python3 打包/check_release.py [--strict]
"""

from __future__ import annotations

import argparse
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SRC = ROOT / "归档盒源码"
RELEASE_RE = re.compile(r"^\d+\.\d+\.\d+$")


def load_metadata() -> tuple[str, str]:
    sys.path.insert(0, str(SRC))
    try:
        import app_metadata  # noqa: PLC0415  (按需导入，避免污染调用方)
    finally:
        sys.path.pop(0)
    return app_metadata.APP_VERSION, app_metadata.APP_VERSION_LABEL


def git(*args: str) -> str:
    result = subprocess.run(
        ["git", "-C", str(ROOT), *args],
        capture_output=True, text=True,
    )
    return result.stdout.strip() if result.returncode == 0 else ""


def main() -> int:
    parser = argparse.ArgumentParser(description="归档盒发版闸门")
    parser.add_argument("--strict", action="store_true",
                        help="额外要求工作区干净（打包脚本应带此参数）")
    args = parser.parse_args()

    version, label = load_metadata()
    errors: list[str] = []
    warnings: list[str] = []

    if label != f"V{version}":
        errors.append(f"APP_VERSION_LABEL={label!r} 与 APP_VERSION={version!r} 不一致")

    if "-dev" in version:
        warnings.append(
            f"{version} 是开发版：不要求 v{version} 标签，"
            "正式发版前请改成三段数字并打标签")
    elif not RELEASE_RE.match(version):
        errors.append(f"正式版号必须是 X.Y.Z 三段数字，当前是 {version!r}")
    else:
        tags = git("tag", "--points-at", "HEAD").splitlines()
        if f"v{version}" not in tags:
            errors.append(
                f"HEAD 上没有 v{version} 标签（当前指向 HEAD 的标签："
                f"{', '.join(tags) or '无'}）。"
                f"发版请先提交并执行 `git tag v{version}`")

    if args.strict and git("status", "--porcelain"):
        errors.append("工作区有未提交改动：构建出的包无法对应到确定的提交")

    for message in warnings:
        print(f"警告：{message}", file=sys.stderr)
    for message in errors:
        print(f"错误：{message}", file=sys.stderr)

    if errors:
        return 1
    print(f"版本检查通过：{version}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
