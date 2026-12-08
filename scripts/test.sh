#!/usr/bin/env bash
# 归档盒测试入口（macOS/Linux 薄封装）：一条命令、一个退出码。
#
#   ./scripts/test.sh              日常回归（跳过慢测，单文件超时 120s）
#   ./scripts/test.sh --slow       发版前（含 10k/50k 索引规模测试，超时 900s）
#   ./scripts/test.sh -k preview   只跑文件名含 preview 的模块
#   PYTHON=/path/to/python ./scripts/test.sh
#
# 真正的逻辑在 scripts/run_tests.py（Windows 用同一份，见 README）。
set -u
ROOT=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
PY="${PYTHON:-python3}"
exec "$PY" "$ROOT/scripts/run_tests.py" "$@"
