# 归档盒 · Windows 验收回报（1.8.4-dev @ 7811838f）

> 分支：`codex/archivebox-ai-workbench`
> 构建/验收代码提交：`7811838f38f16f12e2d4b6dd57264229d8f62a66`
> 之后又提交了 `f9cc1f0b`（只动 `打包/accept_windows_app.ps1`，不影响 ZIP 内容）
> 本回报里的「通过/失败」均为本机实测；脚本驱动项都如实标注，不冒充人工点击。

## 环境

| 项 | 值 |
|---|---|
| 系统 | Windows 11 家庭中文版 25H2（注册表 ProductName 仍显示 Windows 10 Home China，build 10.0.26200） |
| 外壳 | DSH 会话为 workspace-write（低完整性标签），`%LOCALAPPDATA%`、D: 根、`Set-Partition`、WSL 均被拒 |
| 开发解释器 | `.venv-low` · Python 3.14.10 · PySide6 6.12.0（低完整性自建 venv，原因见问题 P6） |
| 构建工具 | Go 1.25.4（`打包\_tools\go\bin\go.exe`） |
| 内嵌运行时 | `python-3.14.0-embed-amd64.zip`，11,994,671 B，SHA256 `8d4d3590c10449d78aa4375f534e6d5f3027d67fdc362dd1a882279db6f90fdf` |

## 测试

```
命令：.venv-low\Scripts\python.exe scripts\run_tests.py --python .venv-low\Scripts\python.exe
环境：PYTHONPATH=<工作区>\_tools_py
      TMP/TEMP=<repo>\.tmp\rt-tmp
      ARCHIVEBOX_OCR_MODELS=<repo>\.tmp\ocr-models
结果：文件：通过 81 ｜ 失败 0 ｜ 未接入 0    用例总数 524
```

- 与 macOS CI 基线（run 48070444801，commit `dd95b23`）完全一致：81 文件 / 524 用例 / 0 失败。
- 唯一跳过：`test_launch_entry` 1 个用例（它验证 macOS 的 `.command` 启动器；Windows 启动入口是 `归档盒.exe`/`启动归档盒.bat`，由打包验收覆盖）。
- 测试侧改动见提交 `7811838f`：新增 `tests/_paths.py`，按交接单 §2.5 的九类根因逐类修测试，产品代码零改动。
- 证据：`.tmp/out/suite2.log`（完整输出）。

## 构建

| 项 | 值 |
|---|---|
| ZIP | `打包\dist\归档盒-1.8.4-dev-windows-x64.zip` |
| 大小 | 275,346,998 字节 |
| SHA256 | `05e3d3a6dac8b3b1b1943a8fe559d77951682686eecba6b23b3f15df6c932f6d` |
| 包内 `app/build_identity.json` | version 1.8.4-dev / commit `7811838f38f16f12e2d4b6dd57264229d8f62a66` / channel windows-x64 |
| 产物自检 | 4200 项；含 `runtime\pythonw.exe`、`app\main.py`、`归档盒.exe`、`资料库\server.py`、`app\build_identity.json`；不含 `tests/`、`.venv/`、`ai.json`、`启动日志.txt`、`__pycache__` |

构建过程说明（两处环境绕路，均记录在问题清单）：

1. 仓库源码目录里有两个 2026-12-01 遗留的 0700 测试目录（`archivebox_good_o_qh8s02`、`archivebox_safe_root_n00q88ol`），当前令牌读不进去，`build_windows.ps1` 的 Copy-SourceTree 会直接 Access denied。因此构建在 `git worktree`（`.tmp/build-repo`，commit 7811838f、工作树干净）里完成。
2. `Compress-Archive` 在本机对 683 MB 草稿目录卡住（ZIP 一直是 0 字节，超过 10 分钟），改用仓库自带的 `打包\zip_unicode.py` 生成，约 1 分钟完成，中文文件名/UTF-8 标志正确。

## 自动包验收

```
命令：powershell -NoProfile -ExecutionPolicy Bypass -File 打包\accept_windows_app.ps1
        -ZipPath 打包\dist\归档盒-1.8.4-dev-windows-x64.zip
        -EvidenceDir .tmp\out\accept-windows-1.8.4-dev
结果：ACCEPT_OK，exit 0，checks 18/18 ok: true
```

- 检查项：exe / runtime_pythonw / identity / commit_not_unknown / library_present /
  smoke_imports / library_directory_help / imports / organize / reopen-undo /
  learning-agent / backup-roundtrip / upgrade-seed / upgrade-check / smoke-gui /
  package_unchanged / no_private_or_tests / no_log_in_package。
- 包指纹前后一致：`4017a0e54c400648c4b905d293e295880607ec549854a40de49cf651d61b8b10`。
- 报告：`.tmp/out/accept-windows-1.8.4-dev/accept_windows_report.json`。
- 为在 PowerShell 5.1 / 受限会话里跑通，验收脚本做了三处兼容（提交 `f9cc1f0b`）：补 UTF-8 BOM、解压改用 .NET ZipFile、启动 exe 改用调用运算符（`Start-Process -NoNewWindow` 在本会话 Access denied）。

## 人工验收（W01–W26）

| 结论 | 数量 | 编号 |
|---|---|---|
| 通过 | 17 | W01 W02 W03 W04 W06 W08 W09 W11 W12 W13 W14 W15 W18 W19 W23 W24 W26 |
| 部分通过 | 1 | W17（默认关已验证；watchdog 事件在受限会话收不到） |
| 不适用 | 7 | W05 W07 W10 W16 W20 W21 W22 |
| 未覆盖 | 1 | W25（Defender 设置不可读） |

上面是 2026-12-09 离屏会话的统计。2026-12-11 在本机控制台桌面补测后，W17、W21、W25 改为通过，当前是通过 20 / 不适用 6（W05 W07 W10 W16 W20 W22）/ 未覆盖 0。细节见下面「桌面会话补测」。

- 方式：离屏 Qt 驱动真实 `MainWindow`（`QWidget.grab()` 截图）+ 打包 exe 冷启动；**不是人工点击**。
- 清单：`.tmp/out/report/W01-W26-验收清单.md`；截图在 `.tmp/out/evidence/`。
- W10 的「不适用」是产品当前明确拒绝跨卷目标（弹窗原文：「这个目标文件夹在另一块磁盘/卷上。第二批第一切片先支持同一磁盘」），不是环境问题，见问题 P2。

## 桌面会话补测（2026-12-11）

本机是控制台登录、中等完整性，管理员组仅拒绝（没有提权）。补的是 12 月 9 日被低完整性会话挡住、而这台桌面现在做得到的项。没有改系统缩放，没有开开发者模式。

| 项 | 结果 |
|---|---|
| W17 监视 | 通过。默认关。打开后 watchdog 收到 `新笔记.txt`，状态栏出现「发现 1 个新文件…不会自动移动。」关掉后监视根清空，再写入文件不再改状态栏 |
| W21 150% + 第二块屏 | 通过。主屏 150%（dpr 1.5）窗口在工作区内，按钮文字不截断。第二块屏 ARZOPA 为 125%、逻辑宽 864，窗口缩到 832×760（最小宽度 820）后仍在工作区内；提示框中心在这块屏上 |
| W25 Defender | 通过。实时保护开着，受控文件夹访问关。整理 moved=1、无错误。该时段 Operational 日志没有新事件。排除项列表要管理员才能看 |
| W18 资料库 | 再确认通过。数据放在 `%LOCALAPPDATA%` 下的临时目录：`/health` 200 `{"ok": true}`，关闭后端口可重新绑定，默认只听 `127.0.0.1`，拒绝 `0.0.0.0` |
| 用户目录 | `%APPDATA%\归档盒` 与 `%LOCALAPPDATA%\归档盒` 都可写，都在仓库外。只写过又删掉探测文件 |

证据：`.tmp/out/desktop-retest-20261211/results.json`，截图 `W21-primary-150.png`、`W21-secondary.png`、`W21-dialog-secondary.png`。

## 真盘卷身份

| 盘符 | 文件系统 | 卷身份 | 两次探测 |
|---|---|---|---|
| C: | NTFS | `win:68C42C93` | 一致 |
| D: | NTFS | `win:420AA01A` | 一致 |
| G: | exFAT（外接固态） | `win:6A12D786` | 一致；G: 同盘整理后仍为 `win:6A12D786` |

- 换盘符未做：`Set-Partition -DriveLetter G -NewDriveLetter H` 返回「拒绝访问」（需管理员）。
- 拔插未做：没有可拔插 U 盘（G: 是外接盘但物理操作与管理员权限都不具备）。
- 证据：`.tmp/out/evidence/volume_identity.json`。

## Linux

未完成，环境阻塞（如实记录，不假装通过）：

- `docker` 不存在（`Get-Command docker` 为空），无法 `docker build/run 资料库`。
- `wsl -l -v` 返回 `Wsl/E_ACCESS_DENIED`（0x80070005），本会话起不了 WSL 发行版。
- `python3`/`bash` 只是 WindowsApps 占位符，不是 Linux 运行时。
- 作为参考：`python -m unittest discover -s 资料库/tests -p test_*.py` 在 Windows 上 **49 tests OK**（48.7s，无失败），说明纯逻辑层可移植；但这不是 Linux 证据。
- 差距清单：见 `.tmp/out/report/Linux记录.md`。

## 遗留问题

见 `.tmp/out/report/问题清单.md`，共 8 条：

1. P1 界面路径展示在 Windows 用 `/`、macOS 用 ` / `（产品显示不一致，测试已兼容两边）。
2. P2 「整理到其他文件夹」明确拒绝跨卷目标（与交接单 W10 的期望不一致，需产品决策）。
3. P3 源码目录残留 0700 测试目录，阻塞构建脚本。
4. P4 `Compress-Archive` 在本机挂起（构建脚本未走 zip_unicode.py）。
5. P5 验收脚本对 PowerShell 5.1/受限会话的兼容性（已修并提交）。
6. P6 受限会话挡住的一批项：2026-12-11 已补 W17、W21、用户目录与资料库。符号链接、改盘符、125% 缩放、API Key 仍不具备。
7. P7 W25：2026-12-11 已读到 Defender 状态并完成一次整理，未见拦截。排除项列表仍要管理员。
8. P8 WinRT OCR 在受限会话 E_ACCESSDENIED（测试已按环境跳过，正常桌面应可用）。

## 证据目录

```
C:\Users\Lenovo\Desktop\归档盒-Windows-免安装\guidanghe\.tmp\out\
├─ suite2.log                         # 全量测试输出（81/524）
├─ build.log                          # 构建草稿（在干净 worktree 里）
├─ accept-windows-1.8.4-dev\          # ACCEPT_OK 报告 + 解压草案 + 验收工作目录
├─ evidence\                          # W01–W26 截图与 JSON 结果
│   ├─ W01-first-use.png … W26
│   ├─ w_accept_results.json
│   ├─ w_extra_results.json
│   ├─ w_static_results.json
│   ├─ w_volume_results.json
│   └─ volume_identity.json
└─ report\
    ├─ Windows验收回报.md（本文件）
    ├─ W01-W26-验收清单.md
    ├─ 问题清单.md
    ├─ Linux记录.md
    └─ 卷身份记录.md
```
