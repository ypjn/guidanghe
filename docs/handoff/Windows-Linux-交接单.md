# 归档盒 · Windows / Linux 端交接单

> 给 Windows 端 DSH（以及顺带做 Linux 验证的人）的执行手册。
> 本机（macOS，M 系列）已完成：测试体系、版本闸门、macOS 构建与原生验收、CI。
> 本单只覆盖 **Windows 原生验证** 与 **Linux 侧的最低限度验证**；不要顺带改 macOS 专属代码。
>
> 代码基线：分支 `codex/archivebox-ai-workbench`，编写时提交 `56b2127`。
> 用该分支**最新**提交；拉取后跑 `git log --oneline -1` 记下实际 commit 写进回报，回滚到旧提交或换分支前先问人。

---

## 0. 你最终要交的东西

按顺序，每完成一段就提交/留证：

| # | 交付物 | 判定标准 |
|---|---|---|
| 1 | Windows 源码测试报告 | `scripts\run_tests.py` 失败 0、未接入 0；失败项逐条给原因 |
| 2 | Windows 原生 ZIP | `打包\dist\归档盒-1.8.4-dev-windows-x64.zip`（名字以脚本输出为准） |
| 3 | 自动验收报告 | `accept_windows_app.ps1` 退出 0，`ACCEPT_OK` 里的检查全过 |
| 4 | 人工点击验收清单 | W01–W26 每项填「实际结果 + 截图路径」，全部有结论 |
| 5 | 真盘卷身份记录 | 至少 1 块 U 盘 + 1 块本地盘的 `win:XXXXXXXX` 前后一致记录 |
| 6 | Linux 记录 | 资料库容器跑通 + POSIX 纯逻辑测试结果 + 差距清单 |
| 7 | 问题清单 | 每条的复现步骤、期望/实际、判断（产品 bug / 测试过期 / 环境问题） |

最后把 1–7 汇总成一段话 + 一个目录路径回复给用户，不要只说「都过了」。

---

## 1. 环境准备

### 1.1 拉代码

```powershell
# 仓库根有 .gitattributes（`* -text`），正常检出就是字节一致；
# 若你之前动过 autocrlf，先执行：git config core.autocrlf false
cd <你的仓库目录>
git fetch origin
git checkout codex/archivebox-ai-workbench
git pull --ff-only
git rev-parse --short HEAD                    # 记下来，写进回报
git status --porcelain                        # 必须为空
```

> 如果上一次批次的目录还留着 `.venv` 和 `打包\_tools\`，直接复用，不要重装。

### 1.2 Python 与依赖

历史批次用的是 **Python 3.14.7**；mac 端是 3.14.8。沿用 3.14.x 即可，不要升 3.15。

```powershell
py -3.14 -m venv .venv
.\.venv\Scripts\python.exe -m pip install --upgrade pip
.\.venv\Scripts\python.exe -m pip install -r 归档盒源码\requirements.txt
```

- `requirements.txt` 里 Windows 专属的 `winrt-Windows.*` 会自动装；`pyobjc-framework-Vision` 是 darwin 条件依赖，Windows 上不会装，这是对的。
- 如果 `winrt-Windows.Media.Ocr` 装不上，把完整报错留下来（这是 Windows OCR 路径的前提），不要跳过继续。

### 1.3 打包工具（做第 3、4 段才需要）

```powershell
# 已有就跳过
& 打包\_tools\go\bin\go.exe version
Test-Path 打包\_tools\python-3.14.0-embed-amd64.zip
```

缺 Go 或 embed zip 时，从上次批次的说明里找下载地址，或用 `打包\构建说明.md` 的口径装；装完把版本写进回报。

---

## 2. 第 1 段：源码测试全绿

### 2.1 怎么跑

Windows 上 **不要用 `scripts/test.sh`**（那是 bash）。用跨平台入口：

```powershell
# 日常回归（跳过慢测，单文件 120s 超时）
.\.venv\Scripts\python.exe scripts\run_tests.py

# 发版前（含 10k/50k 索引规模测试，单文件 900s）
.\.venv\Scripts\python.exe scripts\run_tests.py --slow

# 只跑某几个文件
.\.venv\Scripts\python.exe scripts\run_tests.py -k v11_

# 汇总行应该长这样（mac 上的基线）：
# 文件：通过 81 ｜ 失败 0 ｜ 未接入 0    用例总数 524
```

脚本会：每个测试文件单独子进程、自动设 `QT_QPA_PLATFORM=offscreen`、`PYTHONPATH=归档盒源码`、把启动日志和测试结果写到临时目录。**不会**污染源码树。

### 2.2 达标线与合理差异

- 达标：`失败 0` 且 `未接入 0`。
- macOS 参照基线（GitHub Actions，run 48070444801，commit `dd95b23`）：`文件：通过 81 ｜ 失败 0 ｜ 未接入 0    用例总数 524`，工作区干净检查也通过。
- 用例总数不一定等于 524：Windows 上还有一批只在 Windows 生效的用例会由 skip 变为真跑，数字会变，**以失败数为准**。
- 明确会「多跑」的 Windows 专属项：
  - `tests/test_product_volume.py`：卷序列号身份、junction 逃逸（mac 上 skip）
  - `tests/test_scan_cache_fixes.py`：NTFS ChangeTime 缓存复用（mac 上 skip）
  - `tests/test_product_content.py` / `test_scanned_pdf.py`：PDF 走 pypdf，应真跑

### 2.3 失败怎么判断（重要）

先分类，再动手：

1. **环境问题**（缺包、缺权限、编码）→ 修环境，不改代码。
   - `os.symlink` 报 `WinError 1314`：需要「开发者模式」或管理员；测试里造符号链接的地方可改用 junction，但**不要改产品代码**。
   - 控制台中文乱码：`$env:PYTHONUTF8=1`；`run_tests.py` 已设。
   - 长路径：`git config --system core.longpaths true`（需要管理员），并确认测试目录不在 260 字符边界上。
2. **测试过期**（产品行为是有意改的）→ 改测试断言，并在提交信息里写明依据（`git log -S` 找到改产品的提交）。
3. **产品 bug** → 先写一条最小复现，**不要**为了让测试绿而改断言。把复现记进第 7 项问题清单，交给用户在 mac 端决定怎么修。

判断口诀：`git log -S "<被断言的行为>" -- 归档盒源码` 看改产品的时间是否晚于改测试的时间。晚于 → 测试过期。

### 2.4 本次新增、需要你特别留意的测试

- `tests/test_release_gate.py`：验证发版闸门。Windows 上应全过；如果它失败，说明 `打包\check_release.py` 在 Windows 上的 git 调用有问题，属于必须修的环境问题。
- 41 个历史脚本现在通过 `tests/_legacy_case.py` 以子进程接入 unittest；它们**仍然可以单独直接运行**（`python tests\test_v13_config.py`）。两边行为要一致，不一致就是 bug。

### 2.5 Windows CI 首跑已知红灯（2026-12-08，供你对照）

Mac 端已经把 Windows job 跑起来了（`dd95b23`，run 48070444801）：**524 个用例，56 个文件通过、25 个文件失败**（上一轮 `0d76806` 是 24 个，多出来的一个是 `test_double_root_ui`）。这不是你环境没配好，是这些测试当时只在 macOS 上验证过。按根因归成 9 类，建议按这个顺序修，第 1–8 类是共性问题（修前面几类会连带修好后面多数），第 9 类是单点崩溃：

| # | 根因 | 典型报错 | 涉及文件 |
|---|------|----------|----------|
| 1 | 测试用 `/` 拼期望 key，产品在 Windows 用 `\` | `KeyError: '数学建模/论文.pdf'`、`KeyError: '大二上/数据结构/作业/a.pdf'`、`KeyError: '课程资料/高数/笔记.pdf'` | `test_contest_rules` `test_general_rules` `test_preview_groups` `test_preview_names` `test_project_outputs` `test_v13_config` `test_v14_single_file` `test_v15_long_term_rules` `test_v17_combined` |
| 2 | 界面拼路径用 `" / "`，测试按 `"/"` 比 | `'_已整理/未分类课程/文档' != '_已整理 / 未分类课程 / 文档'` | `test_conflict_row` `test_storage_tree` |
| 3 | 8.3 短路径 + 反斜杠：`realpath` 返回 `RUNNER~1`，界面用 `/` | `'C:\\Users\\RUNNER~1\\…\\高数' not found in '…C:/Users/RUNNER~1/…/复习提纲.pdf'` | `test_first_use_safety` `test_preview_names` `test_stage5_active_learning` |
| 4 | `test_launch_entry` 造 `.venv` 用的是 POSIX 布局 | `FileNotFoundError: [WinError 2]` | `test_launch_entry` |
| 5 | 无符号链接权限（WinError 1314） | `3 项落盘检查未通过`、`FAILED (failures=2, errors=11)` | `test_move_boundary` |
| 6 | sqlite 连接没关就删目录（Windows 不允许） | `PermissionError: [WinError 32] …\\.organizer\\history.db` | `test_recheck_round2_20261114` |
| 7 | OCR 引擎断言写死 macOS 顺序 | `AssertionError: ['windows', 'rapidocr']` | `test_ocr` |
| 8 | 其余单点期望 | `AssertionError: 往年题锚点`、`AssertionError: False is not true`、`FAILED (failures=1)` | `test_manifest_tool` `test_review_followup_20261113` `test_product_content` `test_scanned_pdf` `test_v11_e2e` `test_v11_manual_protect` `test_v12_history_task` |
| 9 | `test_double_root_ui` 在 Windows 上**没有任何输出就退出**，怀疑 Qt 启动/销毁崩溃（需在 Windows 上单独查，Mac 无法复现） | 日志为空、进程非零退出 | `test_double_root_ui` |

修法原则：

- 第 1、2、3 类是**同一件事**：测试里比较路径前先归一化。推荐在 `tests/` 里加一个小 helper（例如 `tests/_paths.py` 的 `rel(path) -> str`，统一 `os.path.normpath(path).replace(os.sep, "/")`），把断言两边都过一遍，**不要改产品输出格式**。界面上的 `" / "` 是给用户看的展示格式，属于产品行为。
- 第 5 类：`test_move_boundary` 用 `os.symlink` 造逃逸场景，Windows 无权限时应当 `skipUnless` 而不是 fail（同 `test_product_volume` 的 `HAS_JUNCTION` 写法）。允许在 Windows 上跳过的判据写进 skip reason，回报里说明跳了几项。
- 第 6 类是**真问题**：测试结束前没关闭 `.organizer/history.db` 的连接。修测试的收尾（`state.close()` / `conn.close()`），别用 `ignore_errors` 掩盖。
- 第 7 类：按 `sys.platform` 断言各自引擎（mac `vision`、Windows `windows`/`rapidocr`），或只断言 `names` 非空且 label 非空。
- 第 4 类：Windows venv 是 `.venv\Scripts\python.exe`，不是 `.venv/bin/python`；测试里按 `os.name` 选布局。
- 第 8 类逐个看：先 `git log -S` 判断是不是测试过期，是产品 bug 的写最小复现，别改断言凑绿。

每修完一类，在 Windows 上重跑 `python scripts\run_tests.py -k <文件>`，全绿后再跑一次全量。**不要**为了绿而删测试。

### 2.6 可选（测试全绿之后）：把 Windows CI 转正

`.github/workflows/tests.yml` 的 `windows` job 目前是观察状态（`continue-on-error: true`，失败不阻断）。你跑通之后：

1. 删掉 `continue-on-error: true` 那一行；
2. 把 job 的 `name` 从 `Windows (x64, Python 3.14) [观察中]` 改成 `Windows (x64, Python 3.14)`；
3. 推一个 commit，确认 Actions 页面上这个 job 变绿；
4. 在回报里写明「Windows CI 已转正」。

---

## 3. 第 2 段：构建 Windows 原生包

### 3.1 先过闸门

```powershell
.\.venv\Scripts\python.exe 打包\check_release.py --strict
```

期望：`1.8.4-dev` 只告警、退出 0。若报「工作区有未提交改动」，把 `git status` 贴出来——**不要**加 `-AllowUnknownCommit` 绕过。

### 3.2 构建

```powershell
$env:ARCHIVEBOX_BUILD_PYTHON = (Resolve-Path .\.venv\Scripts\python.exe).Path

.\打包\build_windows.ps1
```

- Go 与 embed zip 默认从 `打包\_tools\` 找；找不到就显式传：
  `.\打包\build_windows.ps1 -GoExe <path\to\go.exe> -EmbedPythonZip <path\to\python-3.14.0-embed-amd64.zip>`
- 产物：`打包\dist\归档盒-<版本>-windows-x64.zip`，草稿在 `.tmp\windows-build-<commit>-<stamp>\`。
- 构建脚本会自动校验：干净工作树、`check_release --strict`、`qwindows.dll` 存在、`build_identity.json` 的 commit 与实际 HEAD 一致。

### 3.3 构建产物自检（不要跳过）

```powershell
# ZIP 里不应出现：tests/、.venv/、ai.json、启动日志.txt、__pycache__
# 应出现：runtime\pythonw.exe、app\main.py、归档盒.exe、资料库\server.py、app\build_identity.json
```

用 `打包\zip_unicode.py` 或资源管理器各解压一次（中文路径 ZIP 编码问题在 Windows 上要实测一遍）。

---

## 4. 第 3 段：自动化包验收

```powershell
.\打包\accept_windows_app.ps1 `
  -ZipPath .\打包\dist\归档盒-1.8.4-dev-windows-x64.zip `
  -EvidenceDir .tmp\out\accept-windows-1.8.4-dev
```

期望：全程 `[OK]`，末尾 `ACCEPT_OK`，`accept_windows_report.json` 里 `checks` 全 `ok: true`。
它依次跑的是 `product_acceptance.PACKAGED_ACCEPTANCE`：
`imports → organize → reopen-undo → learning-agent → backup-roundtrip → upgrade-seed → upgrade-check → smoke-gui`。

失败时它会 `throw` 出具体检查名，把 `report.json` 和该检查的日志一起带回来。

---

## 5. 第 4 段：原生人工点击验收（本次重点）

上次批次的 Windows 证据是**无头脚本验收**，之后产品又合入了 40+ 提交，其中包含 Windows 专属路径逻辑（junction / 重解析点、`MoveFileExW` 的占用/跨卷错误码）。这一段是机器验不了的部分。

### 5.1 前置

- 用**干净的新用户目录**跑（至少 `%LOCALAPPDATA%\归档盒` 空着），模拟首次使用。
- 准备一个测试根目录，建议结构：

```
D:\AB验收\
├─ 中文 用户名\            ← 中文 + 空格
├─ 很长的路径…\（>200 字符）\
├─ junction目标\  ← mklink /J 指向上面的目录
├─ 占用中\  ← 用 PowerShell 打开一个文件句柄
├─ 只读\    ← 文件设只读
└─ U盘\     ← exFAT U 盘上的目录
```

- 每项截图存 `.tmp\out\evidence\W##-<场景>.png`，**不要**提交进 git。
- 记录表格列：编号 / 步骤 / 期望 / 实际 / 结论（通过/失败/不适用）/ 截图。

### 5.2 清单

| 编号 | 场景 | 步骤 | 期望 |
|---|---|---|---|
| W01 | 首次启动 | 全新用户打开 exe | 首用整页出现；不闪退；中文正常；无管理员权限也能启动 |
| W02 | 中文用户名 | 选 `D:\AB验收\中文 用户名` | 扫描、计划、执行、撤销全程路径正确，无乱码 |
| W03 | 长路径 | 选 `很长的路径…` 目录 | 扫描不崩；执行成功；资源管理器能打开目标 |
| W04 | junction | 根目录里放一个 `mklink /J` 链接指向外部目录 | 扫描不跟随逃逸；计划里不把外部文件算进来；执行不越界 |
| W05 | 符号链接 | `mklink /D` 造一个目录链接 | 同上；若权限不足无法创建，记录并标「不适用」 |
| W06 | U 盘 exFAT | 选 U 盘目录整理 | 移动成功；卷身份 `win:XXXXXXXX` 稳定 |
| W07 | U 盘拔插 | 扫描后拔掉 U 盘再执行 | 明确报错、不丢文件；重新插回后历史/撤销仍可用 |
| W08 | 文件被占用 | 用 PowerShell 占住一个待移动文件 | 该项失败但其它项照常；错误文案说清是占用；源文件不动 |
| W09 | 只读文件 | 目标文件设只读 | 不静默失败；给出可操作提示 |
| W10 | 跨卷移动 | 从 `D:` 整理到 `G:`（或反向） | 走复制+校验+删除；中断后能恢复；不留半截文件 |
| W11 | 撤销 | 执行一批后点撤销 | 全部回原位；SHA 不变；历史状态正确 |
| W12 | 部分恢复批次 | 造一个 `recovered_partial` 批次再撤销 | **应被拒绝**，提示「还有状态未确定的条目，请先核对恢复」 |
| W13 | 重复整理同一目录 | 连续整理两次 | 第二次不重复搬已整理文件；历史里两条批次都可见 |
| W14 | 备份往返 | 备份→恢复 | 内容一致；界面进度不卡死 |
| W15 | AI 无 Key | 设置里不填 Key 点 AI 顾问 | 明确提示未配置；不弹栈；不发网络请求 |
| W16 | AI 有 Key | 填一个有效 Key，跑一次顾问 | 请求成功；失败时错误文案可读（不要贴 Key 到证据里） |
| W17 | 监视开关 | 打开文件夹监视，新增文件 | 默认关；开启后能感知；关掉后不再响应 |
| W18 | 资料库 | 打开资料库页面/服务 | 本机可访问；局域网访问受控；关闭后端口释放 |
| W19 | 搜索 | 搜中文关键词、搜文件名片段 | 结果正确；中文不乱码；无结果时有明确空态 |
| W20 | 高 DPI 125% | 显示设置 125%，重启应用 | 不模糊、不裁切、按钮文字不截断 |
| W21 | 高 DPI 150% + 多显示器 | 150%，窗口拖到第二块屏 | 布局正常；对话框居中在正确屏幕 |
| W22 | 深色/浅色 | 系统切换主题（若产品跟随） | 文字可读、无白底黑字混搭 |
| W23 | 双实例 | 同时开两个 exe | 记录实际行为（当前无单实例锁）；不出现数据损坏 |
| W24 | 冻结后首启 | 用 PyInstaller 之外的正式 ZIP 冷启动 3 次 | 启动时间可接受；无残留进程 |
| W25 | 杀软/Defender | 保持 Defender 开启做一次完整整理 | 不被误杀；若被拦，记录拦截项 |
| W26 | 卸载/清理 | 删除应用目录后重开 | 用户数据目录（`%LOCALAPPDATA%\归档盒`）不被误删；重装后能看到历史 |

> W05/W22 若产品当前不支持，标「不适用」并说明依据，不要硬判失败。
> W23 的结论请如实写「当前没有单实例保护」——这是已知待办，不是本轮要修的。

---

## 6. 第 5 段：真盘卷身份

产品用卷序列号给盘做身份（`win:XXXXXXXX`），换盘符不应导致「同一块盘被认成新盘」。

```powershell
# 记录
Get-Volume | Select-Object DriveLetter, FileSystem, UniqueId, Size
.\.venv\Scripts\python.exe -c "import sys; sys.path.insert(0,'归档盒源码'); import volume_identity as v; print(v.volume_identity('D:\\'))"
```

步骤：

1. 记录 `D:`、U 盘当前身份。
2. 拔掉 U 盘、插到另一个 USB 口、重新分配盘符（磁盘管理里改成 `H:`）。
3. 再取一次身份，应与之前一致（`win:` 前缀相同）。
4. 在应用里确认：历史/索引没有把这块盘当成新盘。
5. 把「盘符 → 身份」对照表写进回报。

`打包\windows_volume_realdisk_check.py` 是现成的检查脚本，可直接跑；跑之前先读它的 `--help`。

---

## 7. 第 6 段：Linux

**产品不承诺 Linux 桌面支持**（GUI 依赖 PySide6，平台分支只覆盖 POSIX 兜底）。Linux 侧只做三件事：

### 7.1 资料库容器

```bash
cd <repo>
docker build -f 资料库/Dockerfile -t archivebox-library:1.8.4-dev .
docker run --rm -p 8787:8787 -v "$PWD/.tmp/out/libdata:/data" archivebox-library:1.8.4-dev
# 另开一个终端
curl -sS http://127.0.0.1:8787/health   # 或 README 里的健康检查路径
```

期望：容器起来、健康检查通、`/data` 有落盘、重启后数据还在。

### 7.2 纯逻辑测试

```bash
python3 -m unittest discover -s 资料库/tests -p 'test_*.py' -v
```

期望：`Ran 49 tests ... OK (skipped=2)`（mac 上的基线；Linux 上同样应为 49 个用例、0 失败）。

### 7.3 桌面回归（只记录，不修）

```bash
QT_QPA_PLATFORM=offscreen python3 scripts/run_tests.py
```

把失败清单原样带回来，并判断：是「Linux 平台分支缺失」（如 `executor._rename_no_replace` 对非 darwin 返回 unsupported）还是「测试假设了 macOS/Windows」。**不要**为了让 Linux 绿而新增平台分支——那是产品决策。

### 7.4 差距清单

用一段话写清：要在 Linux 上真正可用，还差哪些（重命名原子性、文件管理器集成、日志目录、OCR、打包格式）。

---

## 8. 红线

- 不许为了绿而改产品行为；测试与产品冲突时先记录、再问。
- 不许 `git push --force`、不许重写历史、不许动 `.github/workflows/` 里的 macOS job。
- 证据、ZIP、解压目录只放 `.tmp/out/`；**不要提交**大图、ZIP、`.venv`。
- 一个阶段一个提交，提交信息写清「做了什么 + 判定依据」。
- 发现 Windows 专属 bug，写成最小复现（命令 + 期望 + 实际），不要顺手大改。

---

## 9. 回报格式

```markdown
## Windows 验收回报（1.8.4-dev @ <commit>）
- 环境：Windows <build> / Python <ver> / PySide6 <ver>
- 测试：通过 X ｜ 失败 Y ｜ 未接入 Z ｜ 用例 N（命令：…）
  - 失败项：<文件> — 原因分类 — 证据路径
- 构建：ZIP 路径 + 大小 + SHA256
- 自动验收：ACCEPT_OK / 失败检查名
- 人工验收：W01–W26 通过 A / 失败 B / 不适用 C（清单文件路径）
- 真盘：<盘符 → win:身份 对照>
- Linux：资料库 <通过/失败>；桌面测试 <通过/失败数>；差距 <一句话>
- 遗留问题：<编号 + 一句话 + 复现路径>
```

---

## 附录 A：环境变量

| 变量 | 用途 |
|---|---|
| `ARCHIVEBOX_BUILD_PYTHON` | `build_windows.ps1` 用的构建解释器 |
| `ARCHIVEBOX_BUILD_GO` | Go 可执行文件 |
| `ARCHIVEBOX_EMBED_PYTHON_ZIP` | embed Python 压缩包 |
| `ARCHIVEBOX_APP_DIR` | 覆盖应用数据目录（测试用） |
| `ARCHIVEBOX_LOG_DIR` | 覆盖日志目录（测试用） |
| `ARCHIVEBOX_SLOW=1` | 打开慢测 |
| `QT_QPA_PLATFORM=offscreen` | 无头跑 GUI 测试（`run_tests.py` 已设） |

## 附录 B：Windows 分支代码索引

| 关注点 | 位置 |
|---|---|
| 原子重命名（Windows） | `归档盒源码/executor.py:1270 _rename_no_replace_windows`（`MoveFileExW`；80/183 已存在、17 跨卷、32 占用、5 权限） |
| 原子重命名（通用） | `归档盒源码/executor.py:1302 _rename_no_replace` |
| junction/符号链接识别 | `归档盒源码/double_root.py:30 _is_link_like` |
| 卷身份 | `归档盒源码/volume_identity.py`（`win:XXXXXXXX`） |
| 越界防护 | `归档盒源码/safe_root.py:100 unsafe_root_reason`、`:141 affected_reason` |
| NTFS 扫描缓存 | `归档盒源码/scan_cache.py:98/278/301` |
| 日志目录 | `归档盒源码/main.py:11475` |
| 中文 OCR（winrt） | `归档盒源码/ocr_engine.py:71/116` |
| 资料库路径策略 | `归档盒源码/library_agent.py:154` |

## 附录 C：`scripts/run_tests.py` 参数

```
--slow              含慢测（10k/50k 索引），单文件超时 900s
-k <substr>         只跑文件名含 substr 的模块
--python <path>     指定解释器（默认 归档盒源码/.venv 或当前解释器）
```
