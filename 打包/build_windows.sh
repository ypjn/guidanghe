#!/bin/zsh
# 在 Mac 上组装 Windows x64 免安装包。
# PyInstaller 不能跨系统编译，所以这里用官方 Windows 嵌入式 Python，
# 装上 Windows 版依赖，再用 Go 编一个双击启动的 exe。
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
PACK="$ROOT/打包"
CACHE="$PACK/cache"
DIST="$PACK/归档盒-Windows-免安装"
PY_VER="3.14.8"
EMBED_URL="https://mirrors.huaweicloud.com/python/${PY_VER}/python-${PY_VER}-embed-amd64.zip"
EMBED_ZIP="$CACHE/python-${PY_VER}-embed-amd64.zip"
GO_VER="1.25.4"
GO_TGZ="$CACHE/go${GO_VER}.darwin-arm64.tar.gz"
GO_URL="https://mirrors.aliyun.com/golang/go${GO_VER}.darwin-arm64.tar.gz"
GO="$CACHE/go/bin/go"
SITE="$DIST/runtime/Lib/site-packages"
if [[ -n "${ARCHIVEBOX_BUILD_PYTHON:-}" ]]; then
  PYBIN="$ARCHIVEBOX_BUILD_PYTHON"
elif [[ -x "$ROOT/归档盒源码/.venv/bin/python" ]]; then
  PYBIN="$ROOT/归档盒源码/.venv/bin/python"
else
  echo "未找到构建解释器。请设置 ARCHIVEBOX_BUILD_PYTHON。" >&2
  exit 1
fi
INDEX="https://pypi.tuna.tsinghua.edu.cn/simple"

mkdir -p "$CACHE"

if [[ -n "$(git -C "$ROOT" status --porcelain)" ]]; then
  echo "工作区还有未提交改动，不能把当前 HEAD 写成这只成品包的构建提交。" >&2
  git -C "$ROOT" status --short >&2
  exit 1
fi

if [[ ! -x "$GO" ]]; then
  echo "下载 Go ${GO_VER} ……"
  curl -fL --http1.1 --retry 3 -o "$GO_TGZ.part" "$GO_URL"
  mv "$GO_TGZ.part" "$GO_TGZ"
  rm -rf "$CACHE/go"
  tar -C "$CACHE" -xzf "$GO_TGZ"
fi

if [[ ! -f "$EMBED_ZIP" ]]; then
  echo "下载 Windows 嵌入式 Python ${PY_VER} ……"
  curl -fL --http1.1 --retry 3 -A "Mozilla/5.0" -o "$EMBED_ZIP.part" "$EMBED_URL"
  mv "$EMBED_ZIP.part" "$EMBED_ZIP"
fi

rm -rf "$DIST"
mkdir -p "$DIST/runtime" "$DIST/app" "$SITE"

unzip -q "$EMBED_ZIP" -d "$DIST/runtime"

# 嵌入式 Python 默认不加载 site-packages。打开之后才能用到界面库。
PTH=("$DIST"/runtime/python3*._pth)
if [[ ! -f "${PTH[1]}" ]]; then
  echo "没有找到嵌入式 Python 的 ._pth 文件" >&2
  exit 1
fi
ZIPNAME="$(basename "$DIST"/runtime/python3*.zip)"
cat > "${PTH[1]}" <<EOF
$ZIPNAME
.
Lib\\site-packages
..\\app
..
import site
EOF

COMMON_PIP=(
  --target "$SITE"
  --platform win_amd64
  --python-version 3.14
  --implementation cp
  --abi cp314
  --only-binary=:all:
  --upgrade
  --index-url "$INDEX"
  --trusted-host pypi.tuna.tsinghua.edu.cn
)

echo "安装 Windows x64 依赖……"
# 标准 ZIP 只带界面和 PDF 文字提取。不装 watchdog、pypdfium2、RapidOCR。
"$PYBIN" -m pip install "${COMMON_PIP[@]}" pypdf==6.4.0
"$PYBIN" -m pip install "${COMMON_PIP[@]}" --no-deps \
  PySide6==6.12.0 \
  PySide6_Essentials==6.12.0 \
  shiboken6==6.12.0

cp "$PACK/win-launcher/archivebox_dllpath.py" "$SITE/archivebox_dllpath.py"
printf 'import archivebox_dllpath\n' > "$SITE/archivebox_dllpath.pth"

# 只带程序本身，不带测试、虚拟环境和缓存。
for src in "$ROOT/归档盒源码"/*.py; do
  cp "$src" "$DIST/app/"
done
if [[ -d "$ROOT/归档盒源码/icons" ]]; then
  mkdir -p "$DIST/app/icons"
  cp "$ROOT/归档盒源码/icons/"*.png "$DIST/app/icons/"
fi
HANDBOOK="$ROOT/docs/handbooks/2026-11-23-classification-handbook.md"
if [[ -f "$HANDBOOK" ]]; then
  mkdir -p "$DIST/app/handbooks"
  cp "$HANDBOOK" "$DIST/app/handbooks/"
fi

# 资料库放在包根，供 library_agent / directory CLI 导入。
mkdir -p "$DIST/资料库"
for src in "$ROOT/资料库"/*.py; do
  cp "$src" "$DIST/资料库/"
done

# S3 / lead L-01/L-06：去掉 macOS AppleDouble、.DS_Store 与 Python 缓存，
# 否则发行包里会出现成百上千个 ._* 和 __pycache__。
find "$DIST" \
  \( -name '._*' -o -name '.DS_Store' -o -name '__pycache__' \
     -o -name '*.pyc' -o -name '*.pyo' \) \
  -prune -exec rm -rf {} +

if ! find "$SITE/PySide6" -name 'qwindows.dll' | grep -q .; then
  echo "Windows 界面组件不完整：没有 qwindows.dll" >&2
  exit 1
fi

echo "编译 归档盒.exe ……"
(
  cd "$PACK/win-launcher"
  GOOS=windows GOARCH=amd64 CGO_ENABLED=0 \
    "$GO" build -ldflags="-H windowsgui -s -w" -o "$DIST/归档盒.exe" .
)

if [[ -n "$(git -C "$ROOT" status --porcelain)" ]]; then
  echo "工作区还有未提交改动，不能把当前 HEAD 写成这只成品包的构建提交。" >&2
  git -C "$ROOT" status --short >&2
  exit 1
fi
"$PYBIN" "$PACK/check_release.py" --strict
VERSION="$("$PYBIN" -c 'import sys; sys.path.insert(0, sys.argv[1]); from app_metadata import APP_VERSION; print(APP_VERSION)' "$ROOT/归档盒源码")"
COMMIT="$(git -C "$ROOT" rev-parse HEAD 2>/dev/null || echo unknown)"
if [[ -z "$COMMIT" || "$COMMIT" == "unknown" ]]; then
  echo "无法取得构建提交，停止打包。" >&2
  exit 1
fi
"$PYBIN" -c 'import sys; sys.path.insert(0, sys.argv[1]); from app_metadata import write_build_identity; write_build_identity(sys.argv[2], sys.argv[3], "windows-x64")' \
  "$ROOT/归档盒源码" "$DIST/app/build_identity.json" "$COMMIT"

cat > "$DIST/使用说明.txt" <<EOF
归档盒 Windows 免安装版（V${VERSION}）

这是给 64 位 Windows 用的。请把整个文件夹一起拷走，不要只拷「归档盒.exe」。
双击「归档盒.exe」就能打开，不需要安装 Python。

解压后再打开。压缩包里直接双击，程序会缺文件。

第一次如果系统提示「Windows 已保护你的电脑」：
点「更多信息」，再点「仍要运行」。
这个包没有软件发布者签名，适合自己和熟人试用。

如果窗口没有出现，看同一文件夹里新生成的「启动日志.txt」。

整理记录保存在你的账户里，不在这个文件夹里：
%APPDATA%\\归档盒

这个标准包能提取 PDF 里可复制的文字。
文件夹监视和扫描版 PDF 渲染没有打进这个包；菜单可以打开，缺少组件时会保持关闭。
AI 补充分类默认关闭，程序不内置任何密钥；只有你自己打开并填写密钥后才会发请求。

Apple 芯片的 Mac 请用另一份「归档盒.app」，不要用这个 exe。
构建提交：${COMMIT}
EOF

mkdir -p "$PACK/dist"
ZIP="$PACK/dist/归档盒-${VERSION}-windows-x64.zip"
rm -f "$ZIP"
"$PYBIN" "$PACK/zip_unicode.py" "$DIST" "$ZIP"
shasum -a 256 "$ZIP" | tee "$PACK/dist/SHA256SUMS-windows.txt"
echo "已生成：$DIST/归档盒.exe"
echo "压缩包：$ZIP"
echo "构建提交：$COMMIT"
