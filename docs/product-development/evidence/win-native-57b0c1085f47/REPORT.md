# Windows 原生验收报告：归档盒 1.8.3（构建 57b0c1085f47）

## 起点与候选

| 项 | 值 |
| --- | --- |
| 远端分支 | `origin/product/win-native-accept` |
| 起点 SHA | `632f4393e771db0a20bf842eff544b6686d9dc76`（已确认包含 `5453627535ac64d153530d057d2065e8b5261807`） |
| 构建 / 候选 SHA | `57b0c1085f4770b661e9ed935c2fb2efda54dd7e`（证据目录按 12 位 `57b0c1085f47`） |
| 修复提交 | `57b0c108 fix: 最近空间写入失败时不再卡死界面` |
| 改动文件 | `归档盒源码/recent_spaces.py`，`归档盒源码/tests/test_recent_spaces_write_fail.py`（新增） |
| 候选 ZIP | `打包/dist/归档盒-1.8.3-57b0c1085f47-windows-x64.zip`（不入库） |
| ZIP SHA-256 | `6fc147faa0c30dae61dc784ff5b7ba93cd06d5afc5fed0a51e4cc6829e1e85f9`，269168764 字节 |
| 包内构建身份 | `app/build_identity.json` 的 commit = `57b0c1085f4770b661e9ed935c2fb2efda54dd7e`，平台 `windows-x64`，版本 1.8.3 |
| 旧 ZIP | `打包/dist/归档盒-1.8.3-windows-x64.zip`（632f439 构建，SHA-256 `e10edd63…`）保留未删 |

## 环境

- Windows 11 家庭版 中文版，10.0.26200
- 缩放：100%（AppliedDPI 96，`GetDpiForSystem` = 96）
- 开发 venv Python 3.14.10；包内嵌入式运行时 Python 3.14.0（`runtime\python.exe`）
- Go 1.25.4（`打包\_tools\go\bin\go.exe`）
- 嵌入式 Python ZIP：`打包\_tools\python-3.14.0-embed-amd64.zip`，11994671 字节，SHA-256 `8d4d3590c10449d78aa4375f534e6d5f3027d67fdc362dd1a882279db6f90fdf`
- pip 缓存：`%LOCALAPPDATA%\pip\cache`

## 自动验收

- `打包/accept_windows_app.ps1` 退出码 0，报告 `accept_windows_report.json`（18/18 检查 ok，指纹前后一致 `4e4b6d26…`，包内无测试或私有文件，无日志）。
- 报告里的用户目录已替换为 `%USERPROFILE%`，其余内容未改。

## 原生桌面验收结果

### 通过

| 项 | 证据 |
| --- | --- |
| 预览完成后顶部显示「预览完成」，停在第 2 步「核对预览」 | `screens/08-after-cancel-preview.png` |
| 点「开始整理」进入第 3 步 | `screens/09-after-execute.png` |
| 确认框只列勾选项（已选 4/11，跳过 7 个未勾选） | `screens/07-confirm-dialog-checked-only.png` |
| 确认框取消后回到预览，未移动任何文件 | `checks/manifest-before-execute.json`，08 |
| 真实整理：4 个勾选文件移动，内容 SHA-256 不变，7 个未勾选文件不动 | `checks/compare-execute.txt` |
| 从历史撤销整批：11 个文件相对路径与 SHA-256 与执行前完全一致 | `checks/compare-undo.txt`，`screens/10`、`11` |
| 同名冲突：目标已有同名文件时自动改名为「讲义 (1).txt」，已有文件内容不变 | `checks/compare-conflict.txt`，`screens/16` |
| 改名批次撤销：「讲义 (1).txt」放回原名，12 个文件全部与基线一致 | `checks/compare-conflict-undo.txt`，`screens/17`、`18` |
| 「总管家」打开设置（无 API Key），取消后本地结构摘要仍可见 | `screens/12`、`13` |
| 侧栏「AI 管家」打开设置（无 API Key），取消后预览与本地摘要仍可见 | `screens/14`、`15` |
| 路径回车时界面卡死（`tempfile.mkstemp` 在 Windows 反复重试，修复为单次 `os.open(O_EXCL)`，修复提交 57b0c108）已复现并修复；修后 GUI 回车路径不再卡死，回归测试 0.025 秒通过 | 修复前后对照见 `repro/`（修前挂起、修后通过的 unittest 输出），修后 GUI 截图见 `screens/04`、`05` |

### 失败

| 编号 | 项 | 复现步骤 | 实际结果 | 状态 |
| --- | --- | --- | --- | --- |
| F1 | 计划过期后旧预览仍可确认执行 | 1. 选样例目录，扫描，得到预览「计划 12 个文件」。2. 预览完成后，在样例目录新增一个文件。3. 不重新扫描，点「开始整理」。 | 弹出确认框，仍写「扫描纳入 12 个文件」，与磁盘 14 个文件不一致。取消后磁盘无变化（`checks/compare-stale.txt`，`screens/19`）。确认执行的话，会按旧预览移动 5 个文件（未执行）。 | 未修，需决定修法（见下） |
| F2 | Windows 上增量扫描缓存永远写入失败 | 任意一次扫描，查看 `%TEMP%` 样例下的启动日志。 | 日志：`增量缓存写入失败，本次计划不受影响：[Errno 13] Permission denied ...\.organizer`。原因：`scan_cache._open_organizer` 用 `os.open(目录, O_RDONLY\|O_DIRECTORY\|O_NOFOLLOW)`，Windows 的 CRT 没有这两个标志，对目录打开报 EACCES。计划与文件不受影响，缓存不生效。 | 未修（非阻塞） |

### 未测

| 项 | 原因 |
| --- | --- |
| 真盘登记、安全弹出、离线、接回、卷身份 | 没有用户明确授权的只读资料目录或可写样例目录，按要求不挑个人盘 |
| WSL 对比 | 本轮不使用，不计入 Windows 原生结果 |
| 扫描误删、整包撤销、保护语义、搜索截断 的回归 | 本轮未专项执行（撤销已覆盖整批撤销和改名撤销） |
| 手动保护目录（非默认分类跳过） | 本轮只验证了默认分类对「不整理的目录」的处理，未做手动保护设置 |
| 按文件撤销、关闭程序后的完整重开撤销 | 未专项执行 |

### 待确认（不是明确缺陷）

- 首屏主按钮是「选择文件夹」，「扫描」在选定文件夹后出现。验收文案要求「首次按钮叫「扫描」」，需要确认是否指选定路径后的第一个按钮。

## 进程与观察

- 早先两次启动的程序在约 60 秒后以退出码 -1 结束，启动器记录了「启动失败」。整理之后，第三个进程在无错误日志的情况下消失。Windows 应用事件日志里没有对应的崩溃记录，原因未定位。第四次启动（22:26）已稳定运行超过 25 分钟，撤销在该进程内完成。
- 「整理完成」提示框在「功能」弹窗关闭后才出现，疑似被模态弹窗压住，未深究。
- 验收过程中通过 UI Automation 与坐标点击操作，程序启动使用 .NET `Process.Start`，不是资源管理器里的人工双击。

## 已知问题（未在本候选修复）

- `test_product_index`：WinError 1314（创建符号链接需要权限）导致的既有失败。
- `P2-21`：版本断言仍是 `V1.8`，与 1.8.3 不一致，既有失败。
- `SHA256SUMS-windows.txt` 文件名显示为 `???`（编码问题）。

## Mac 回归项（未在 Mac 上运行）

- `归档盒源码/recent_spaces.py` 改动：保存、置顶、移除最近空间；写入失败时的提示文案与恢复。
- `归档盒源码/tests/test_recent_spaces_write_fail.py`：写入失败时的快速返回与旧文件保留。

## 截图说明

- 截图均为归档盒窗口或对话框区域裁剪，不含其他应用内容。
- 路径文字中含 Windows 账户名的部分未做遮挡，如需脱敏请再处理。
- 已删除的全桌面截图（含个人聊天内容）已按要求移入系统回收站，未永久删除，也未入库。

## 核对清单

- `checks/manifest-*.json`：相对路径与 SHA-256 清单。
- `checks/compare-*.txt`：执行、撤销、同名冲突、陈旧预览的前后对照。
