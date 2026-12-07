#!/usr/bin/env bash
# 归档盒测试入口：一条命令、一个退出码。
#
#   ./scripts/test.sh              日常回归（跳过慢测，单文件超时 120s）
#   ./scripts/test.sh --slow       发版前（含 10k/50k 索引规模测试，超时 900s）
#   ./scripts/test.sh -k preview   只跑文件名含 preview 的模块
#   PYTHON=/path/to/python ./scripts/test.sh
#
# 每个测试文件都在独立子进程里跑：一个文件崩了/卡住不会拖死整轮，
# 也不会把 tempfile 之类的进程级状态泄漏给下一个文件。
set -u

ROOT=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
SRC="$ROOT/归档盒源码"
SLOW=0
FILTER=""
while [ $# -gt 0 ]; do
  case "$1" in
    --slow) SLOW=1; shift ;;
    -k) FILTER="${2:-}"; shift 2 ;;
    -h|--help) sed -n '2,12p' "${BASH_SOURCE[0]}"; exit 0 ;;
    *) echo "未知参数：$1" >&2; exit 2 ;;
  esac
done

PY="${PYTHON:-}"
if [ -z "$PY" ]; then
  if [ -x "$SRC/.venv/bin/python" ]; then
    PY="$SRC/.venv/bin/python"
  else
    PY=python3
  fi
fi
if ! "$PY" -c 'import PySide6' >/dev/null 2>&1; then
  echo "当前解释器不可用（缺 PySide6）：$PY" >&2
  echo "指定解释器：PYTHON=/path/to/python $0" >&2
  exit 2
fi

export QT_QPA_PLATFORM="${QT_QPA_PLATFORM:-offscreen}"
export PYTHONPATH="$SRC${PYTHONPATH:+:$PYTHONPATH}"
if [ "$SLOW" -eq 1 ]; then
  export ARCHIVEBOX_SLOW=1
  TMO=900
else
  TMO=120
fi

cd "$SRC" || exit 2

LOG=$(mktemp -t archivebox-test-XXXXXX) || exit 2
# 兜底：源码运行默认把「启动日志.txt」写进包根目录，测试一律改写到临时目录。
export ARCHIVEBOX_LOG_DIR=$(mktemp -d -t archivebox-test-logs-XXXXXX) || exit 2
trap 'rm -f "$LOG"; rm -rf "$ARCHIVEBOX_LOG_DIR"' EXIT

pass=0
fail=0
empty=0
total=0
failed_list=""
empty_list=""

for f in tests/test_*.py; do
  name=$(basename "$f" .py)
  if [ -n "$FILTER" ]; then
    case "$name" in *"$FILTER"*) ;; *) continue ;; esac
  fi
  "$PY" -m unittest "tests.$name" >"$LOG" 2>&1 &
  pid=$!
  ( sleep "$TMO"; kill -TERM "$pid" 2>/dev/null ) &
  wd=$!
  wait "$pid"
  rc=$?
  kill "$wd" 2>/dev/null
  wait "$wd" 2>/dev/null

  n=$(sed -n 's/^Ran \([0-9][0-9]*\) test.*/\1/p' "$LOG" | tail -1)
  n=${n:-0}
  total=$((total + n))

  if [ "$n" -eq 0 ] && grep -q 'NO TESTS RAN' "$LOG"; then
    # 脚本式测试：只有直接执行 __main__ 才跑，unittest 下看不见（exit 5）。
    empty=$((empty + 1))
    empty_list="$empty_list $name"
  elif [ "$rc" -ne 0 ]; then
    fail=$((fail + 1))
    failed_list="$failed_list $name"
    echo "FAIL  $name  (exit $rc, $n 个用例)"
    tail -n 18 "$LOG" | sed 's/^/      /'
  elif [ "$n" -eq 0 ]; then
    empty=$((empty + 1))
    empty_list="$empty_list $name"
  else
    pass=$((pass + 1))
    printf 'ok    %-44s %s\n' "$name" "$n"
  fi
done

echo "──────────────────────────────────────────────────────────────"
echo "文件：通过 $pass ｜ 失败 $fail ｜ 未接入 $empty    用例总数 $total"
if [ -n "$failed_list" ]; then
  echo "失败文件：$failed_list"
fi
if [ -n "$empty_list" ]; then
  echo "未接入 unittest（跑 0 个用例，待改造）："
  printf '%s\n' "$empty_list" | tr ' ' '\n' | sed '/^$/d;s/^/  - /'
fi
[ "$fail" -eq 0 ]
