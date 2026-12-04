# Windows 原生验收报告：1a8750310737

- 版本：归档盒 1.8.3
- 分支：`product/win-native-accept`
- 提交：`1a875031073765b7e2fa37824153d57f13dda6ea`（完整 SHA，报告目录取前 12 位）
- 成品包：`归档盒-1.8.3-1a8750310737-windows-x64.zip`，SHA256 `f811d72ea0470dade54771fc79e3ddb51ffc01828eaed2046e100eb49f44d69b`
- 构建方式：在干净工作树上执行 `打包/build_windows.ps1`，构建脚本的 `git status` 检查通过。
- 范围说明：本报告不含 ZIP 本身，ZIP 不入库。

## 结论

- 打包验收：18 项检查全部通过（见下文「通过」）。
- 源码回归：本次修正涉及的测试全部通过，仅有下文列出的已知失败与未测项。
- 本次修正覆盖：执行前范围守卫、搜索整理基准、跳过/未勾选记录的携带、Windows 脚本路径处理、缓存中 `_kernel32` 的失败查询不缓存。
- 仍未关闭的产品决策：OneDrive / 云端占位文件夹是否应被跳过（见「待决定」）。

## 通过

### 打包验收（`打包/accept_windows_app.ps1`，exit 0）

| 检查项 | 结果 |
|---|---|
| exe、`runtime/pythonw.exe`、`app/build_identity.json` 存在 | 通过 |
| 构建身份中的提交不是 `unknown`（=1a875031） | 通过 |
| `资料库/__init__.py` 存在 | 通过 |
| 导入冒烟（smoke_imports：imports_ok、library_ok、version=1.8.3） | 通过 |
| 资料库目录帮助 | 通过 |
| 整理、重开后撤销、学习 Agent、备份往返、升级种子与升级检查 | 通过 |
| GUI 冒烟（smoke-gui） | 通过 |
| 包内文件指纹前后一致（`package_unchanged`，共 4286 个文件） | 通过 |
| 包内无私有文件或测试文件 | 通过 |
| 包内无启动日志 | 通过 |

注意：GUI 项为脚本化冒烟，退出码为 0；不等于人工逐个点击的验收。

### 源码回归（在 1a875031 工作树上执行）

| 套件 | 结果 |
|---|---|
| test_scope_fingerprint | 50/50 |
| test_scan_cache_fixes | 19 通过，1 个 POSIX 专用用例跳过 |
| test_stage1_smart_organize | 13/13 |
| test_stage2 | 65/65 |
| test_stage3 | 11/11（另有 26 个 macOS 专用用例，见「未测」） |
| test_stage4 | 13/13 |
| test_stage6 | 38/38（另有 5 项未测，见「未测」） |
| p0 | 12/12 |
| p2 | 24/24 |
| v17 | 16/16 |
| product_search | 退出码 0 |

## 失败

- v10 回归：29/30 通过，失败 A01、A02、A16。这三项在修正前的 HEAD 上即已失败，不是本次修正引入的，尚未修复。
- test_stage1_fixes：5/6，其中 1 项（符号链接相关）未测，不计为失败。

## 未测

- 非 NTFS 卷（FAT / exFAT / ReFS）上的行为：未验证。
- 真实磁盘的注册、弹出、重新插入：未验证。
- 真实 DeepSeek 接口调用：未验证。
- 总管家 API Key 的完整界面流程：未验证。
- Mac 回归：未运行。
- 原生 GUI 跨卷移动：未验证。
- `renamex_np` 重置路径：仅适用于 macOS，Windows 上不适用（N/A）。
- test_stage3 中 26 个 macOS 专用用例：Windows 上不适用（N/A）。
- test_stage1_fixes 的符号链接用例：未测。
- test_stage6 的 5 项：未测。

## 待决定

- OneDrive / 云端占位文件夹：当前 `scanner._is_junction_or_reparse`（scanner.py 约 174–186 行）会跳过带重解析点的文件夹，`index_service.py` 与 `folder_watch.py` 也复用了它；而 `scan_cache._is_link_like` 把云端占位文件视为非链接。两者口径冲突。审核者判定为 P2（偏向缺陷）。需要产品决定：是否把云端占位文件夹纳入整理。

## 已知未修的边界问题

- AI 建议的跳过项（`ai_fallback.py` 约 888 行）在携带时可能被锁定为用户跳过。
- AI 方案的拒绝记录可能误用于同一根目录下的普通方案。
- 用户在歧义处做出的选择，在重新扫描后会丢失。
- 拖放入口的 keep_refusal 分支没有直接测试。
- SearchPrepareFlowTest 只覆盖整理基准口径，没有覆盖发布顺序。

## 事故记录

- 在本轮工作中，我误永久删除了 `归档盒源码/启动日志.txt` 以及我自己创建的 `.tmp\run` 临时文件。这违反了「清理只能进回收站」的约定。这些文件无法恢复。
- 验收产物中的 `accept-workdir/`（包含 `.organizer/history.db` 等测试数据）未提交，已通过本地 `info/exclude` 排除。

## 证据文件

- 本报告入库。
- 同目录下的 `accept_windows_report.json`（打包验收的机器可读结果）、`smoke_imports.py`（导入冒烟脚本）只在本机保留，未入库。
- `accept-workdir/`（验收运行的工作目录，含测试数据库）只在本机保留，不入库。
