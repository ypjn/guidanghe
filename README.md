# 归档盒

[![tests](https://github.com/ypjn/guidanghe/actions/workflows/tests.yml/badge.svg)](https://github.com/ypjn/guidanghe/actions/workflows/tests.yml)

本地桌面文件整理工具，当前开发版本 **V1.8.4-dev（1.8.4-dev）**，对外发布版为 V1.8.3。用 Python、PySide6 和 SQLite。默认离线：不调用付费接口，不上传文件正文，也不做云盘。

选一个文件夹后，可以预览整理方案，确认后才移动文件。每次移动都有历史，可以撤销。模型和建议只生成方案，文件变更仍然走预览、确认、执行和撤销。

## 下载（成品包）

产品页：[https://guidanghe.apps.grok.bot/](https://guidanghe.apps.grok.bot/)（源码在仓库 `website/`）。Mac 与 Windows **不是同一套安装包**。

2026-12-11 在 Windows 上按提交 `5f98879c` 重新打了两只免安装包，并用 `打包/accept_windows_app.ps1` 验收通过（imports、整理、撤销、学习建议、备份、升级、离屏窗口）。这台机器打不出 macOS DMG，Apple 芯片包仍是 1.8.3。

| 平台 | 形态 | 获取 |
| --- | --- | --- |
| **Windows x64 标准包** | 免安装 ZIP，约 263 MB。界面和 PDF 可复制文字。不含监视、扫描渲染、OCR | [归档盒-1.8.4-dev-5f98879cad65-windows-x64.zip](https://github.com/ypjn/guidanghe/releases/download/v1.8.4-dev-20261211/归档盒-1.8.4-dev-5f98879cad65-windows-x64.zip) |
| **Windows x64 完整包** | 免安装 ZIP，约 378 MB。另含文件夹监视、扫描版 PDF 渲染、RapidOCR 和 Windows 系统文字识别，默认都关闭 | [归档盒-1.8.4-dev-windows-x64-full.zip](https://github.com/ypjn/guidanghe/releases/download/v1.8.4-dev-20261211/归档盒-1.8.4-dev-windows-x64-full.zip) |
| **macOS Apple 芯片** | 1.8.3 的 `.app` + 只读 DMG，约 152 MB | [归档盒-1.8.3-macos-arm64.dmg](https://github.com/ypjn/guidanghe/releases/download/v1.8.3-20261205/guidanghe-1.8.3-20261205-macos-arm64.dmg) |

Windows 发布页：[v1.8.4-dev-20261211](https://github.com/ypjn/guidanghe/releases/tag/v1.8.4-dev-20261211)。Mac 与更早的 Windows 包：[v1.8.3-20261205](https://github.com/ypjn/guidanghe/releases/tag/v1.8.3-20261205)（提交 `2bc8967`）。

**SHA-256**

```
19dc61753f347a5b66485d41172b2c5ce5eecab201011e68236e93e038f040f4  归档盒-1.8.4-dev-5f98879cad65-windows-x64.zip
e2433f1b41c1e6a1e3752f3ef2637282a64106963b6119e45b9c3038a50cb2c3  归档盒-1.8.4-dev-windows-x64-full.zip
d322c123c2a9e1ccf4f2e4c1adb73144157e51cb2eddff6328fa1fcce2e9a433  guidanghe-1.8.3-20261205-macos-arm64.dmg
```

两只 Windows 包都未签名，SmartScreen 可能提示未知发布者，请先对照哈希。Mac 包是本机 ad-hoc 签名，没有 Apple 公证。

标准包依赖是 PySide6 6.12.0 和 pypdf 6.4.0。完整包再加 watchdog 7.1.1、pypdfium2 5.15.2、rapidocr 3.10.0、onnxruntime 1.31.1 和 Windows 系统文字识别组件。Mac 1.8.3 包包含监视和扫描识别，默认都不开。

> **不做本地大模型**；AI 仅自备 API。

## 现在能做什么

- 按课程、类型或学期规则整理文件，并撤销到原来的位置
- 确认框列出真实目标文件夹和文件；已经在自己文件夹里的文件默认不勾选
- 顶部路径可以单击修改。点到别处不切换文件夹，回车才切换；Esc 取消
- 预览表头有「全选」，只作用于当前看得到的文件
- 从改单记录里提出学习建议；确认后才写成偏好
- **AI 整理顾问**：先扫目录结构，再多轮对话调整；可生成主界面可勾选预览（需自备 API Key）
- 标题栏有 **AI 管家**，打开的是同一个顾问窗口。一句话查找仍在侧栏，整理和查找分开
- 登记多个文件夹，做本地索引和增量更新
- 在已登记的空间里按文件名和正文搜索，包括 PDF 里可复制的文字和中文
- 勾选「识别图片文字」后，没有文字层的 PDF 最多渲染前 5 页再识别。Mac 包和 Windows 完整包可以做；Windows 标准包没有渲染组件
- **文件夹监视**在「设置」里，默认关闭。打开后只提示当前空间有新文件，不自动移动。Windows 标准包没有这个组件，完整包有
- 受保护的项目可以只读纳入索引，但不会因此被移动
- 本地版本备份与恢复到新空目录

语义检索还没有做，搜索窗口里写了这一点。程序不内置任何 AI 密钥。

分类手册在 `docs/handbooks/2026-11-23-classification-handbook.md`。主窗口的分类包默认是学习，仍使用课程、竞赛、项目、校园事务。换成财务、证件等包之后，一次只带那个包的标准名；模型不能自造类别，路径由程序填写。分过的文件记在该文件夹的 `.organizer/handbook/`，下次打开沿用。按类型整理不使用这本手册。

## Mac / Windows 两套方案（对照）

| | macOS（arm64） | Windows（x64） |
| --- | --- | --- |
| 构建 | `打包/build_mac.sh` → `.app` + DMG | `打包/build_windows.ps1` → 免安装 ZIP |
| 验收 | `打包/accept_mac_app.sh` | `打包/accept_windows_app.ps1`（与 Mac 同一组产品命令） |
| 运行时 | PyInstaller 冻结应用 | 嵌入式 Python + Go 启动器 `归档盒.exe` |
| 签名 | 本地 ad-hoc；开发者签名/公证未做 | 未签名 |
| OCR | 系统 Vision；扫描版 PDF 用 pypdfium2 | 标准包不含。完整包含 RapidOCR、系统文字识别和 pypdfium2 |
| 用户数据 | `~/Library/Application Support/归档盒`、`~/Library/Logs/归档盒` | `%APPDATA%\归档盒`、`%LOCALAPPDATA%\归档盒` |

源码与业务逻辑同一套；**分发物、依赖裁剪和系统对接分开维护**。细节见 [打包/构建说明.md](打包/构建说明.md)。

## 运行（源码）

需要 Python 3.14，以及 `归档盒源码/requirements.txt` 里的依赖。在 macOS 上还需要系统自带的 Vision（通过 `pyobjc`）。仓库里可以没有 `.venv`。

```sh
python3 -m venv .venv
.venv/bin/python -m pip install -r 归档盒源码/requirements.txt
cd 归档盒源码
../.venv/bin/python main.py
```

Windows PowerShell 示例：

```powershell
py -3.14 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r 归档盒源码\requirements.txt
cd 归档盒源码
..\.venv\Scripts\python.exe main.py
```

界面是中文的。先选择要整理的文件夹，再生成预览。要用联网 AI，请打开「设置 → 配置 AI 接口」粘贴自己的 Key 或厂商脚本。

## 数据放在哪里

| 内容 | macOS | Windows |
| --- | --- | --- |
| 方案库、全局偏好、AI 设置、顾问会话 | `~/Library/Application Support/归档盒` | `%APPDATA%\归档盒` |
| 启动日志 | `~/Library/Logs/归档盒` | `%LOCALAPPDATA%\归档盒` |
| 某个文件夹的整理历史、偏好、撤销 | 该文件夹下的 `.organizer` | 同左 |
| 多空间索引和正文片段 | 应用数据目录里的 `index/index.db` | 同左 |

这些都不写进 `.app`、DMG、ZIP 或源码包。索引可以重建。整理历史、偏好和撤销记录在升级时保留。

测试时可以用 `ARCHIVEBOX_APP_DIR`、`ARCHIVEBOX_LOG_DIR`、`ARCHIVEBOX_INDEX_DB` 把上述路径指到临时目录。

## 测试

在仓库根目录执行，一条命令、一个退出码。每个测试文件跑在独立子进程里，界面测试自动使用离屏 Qt。

```sh
./scripts/test.sh              # 日常回归：跳过慢测，单文件超时 120s
./scripts/test.sh --slow       # 发版前：含 10k/50k 索引规模测试
./scripts/test.sh -k preview   # 只跑文件名含 preview 的模块
```

Windows 上不依赖 bash，用同一个跨平台入口：

```powershell
.\.venv\Scripts\python.exe scripts\run_tests.py
```

`scripts/test.sh` 只是 `scripts/run_tests.py` 的薄封装，两边行为一致。GitHub Actions 在 macOS 与 Windows 上各跑一遍（Windows 任务目前是观察状态，见 [交接单](docs/handoff/Windows-Linux-交接单.md)）。

输出末尾一行 `文件：通过 N ｜ 失败 M ｜ 未接入 K    用例总数 T`，`M>0` 时退出码为 1。
「未接入」是 unittest 下跑 0 个用例的文件；现在应为 0——早期用 `main()`/`check()` 写的历史脚本通过 `tests/_legacy_case.py` 以子进程方式接入，仍可单独 `python tests/<文件>.py` 运行并保留原来的逐项输出。

用别的解释器时：`PYTHON=/path/to/python ./scripts/test.sh`，或 `python scripts/run_tests.py --python /path/to/python`。

CI 在跑完测试后还会检查 `git status --porcelain` 是否为空：测试把产物写回被跟踪文件会立刻变红。

AI 顾问全流程（假传输 + 截图证据）：

```sh
cd 归档盒源码 && QT_QPA_PLATFORM=offscreen python3 tests/desktop_check_ai_consult_flow.py
```

更早的阶段测试仍在 `tests/` 里，文件名带阶段或日期。

## 打包

- **macOS（Apple 芯片）**：`打包/build_mac.sh` 生成 `.app` 和只读 DMG；解释器通过 `ARCHIVEBOX_BUILD_PYTHON` 传入。
- **Windows x64**：`打包/build_windows.ps1` 生成免安装 ZIP。
- 打包前会自动跑 `打包/check_release.py --strict`：正式版号必须先打 `v<版本>` 标签，避免出现「同一个版本号、多只包」。

步骤、依赖和验收命令见 [打包/构建说明.md](打包/构建说明.md)。请使用本仓库最新提交重新构建；旧安装包可能不含搜索修复、备份、卷身份或 AI 顾问。Apple 开发者签名/公证与 Windows 代码签名都还没做。

## 目录

现在要用的：

- `归档盒源码/`：程序和测试。入口是 `main.py`，也可以双击根目录的 `启动归档盒.command`
- `打包/`：Mac / Windows 构建与验收脚本
- `website/`：下载页。线上页面以这里为准
- `资料库/`：本机目录服务，测试和桌面整理分开
- `docs/handbooks/`：分类手册
- `docs/product-development/`：桌面产品进度、验收与证据（含 AI 顾问截图）
- `docs/handoff/`：Windows / Linux 端交接单（交给另一台机器上的 DSH 执行）

根目录里这些是历史记录或另一份页面，不是 1.8.3 的成品：

- `index.html`、`styles.css`、`main.js`：给 Apps 发布用的页面副本，内容和 `website/` 不完全相同
- `归档盒_V1.7_Windows开发交接_20261110.zip`、`归档盒_V1.7_Windows开发交接_20261110_UTF8.zip`、`归档盒_V1.7_Windows迁移开发完整包_20261110.zip`：2026-11-10 的源码交接包
- `归档盒-过程记录.md`、`归档盒-交接文档_V1.7_20261112.md`、`归档盒-真人试用清单_V1.7.md`、`归档盒-日常试用记录.md`：当时的记录
- `LINUX下一步.md`：资料库的后续步骤，写的是分支 `product/desktop-finish-win`
- `课程交付/`、`归档盒-项目设计/`、`归档盒-分类清单/`：课程材料和历史设计。产品开发不改这些记录，里面的路径仍按当时的仓库根目录来写

## 还没做

Apple 开发者签名/公证，Windows 代码签名，1.8.4-dev 的 macOS DMG（要在 Mac 上打），Windows 真盘拔插（清单见 [交接单](docs/handoff/Windows-Linux-交接单.md)）。同步、NAS 和手机不在这一版里。1.8.4-dev 的两只 Windows 包已在本机做过自动验收。
