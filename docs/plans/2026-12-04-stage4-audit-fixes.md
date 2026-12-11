# 阶段 4 审核缺口修改计划

> **For agentic workers:** execute this plan task-by-task, in order. Steps use checkbox (`- [x]`) syntax for tracking. Track tasks with your plan/todo tracking tool; do not start a task until the previous task's verification step passed.

**Goal:** 合上审核里仍开着的两处口：确认后的正文在真正发出前变了就整批停住，取回时不删、不截断不属于这次任务的临时文件；版本弹窗和取回主按钮与实际数据一致。

**Architecture:** 已确认的 SHA-256 传到 `upload_file`，在任何 PUT 之前用即将发送的那次读取结果比较；`.organizer` 在 `upload_local` 里直接拒绝。取回的独占暂存和禁止覆盖留在 `资料库/client.py` 的 `download_content` 里，不从资料库去导入归档盒界面代码。`retrieve_into` 不再删除自己没有独占创建的路径。

**Tech Stack:** Python 3、PySide6、现有 `unittest`。测试在 `归档盒源码` 下用 `python3 -m unittest`，资料库客户端测试在仓库根目录用 `python3 -m unittest 资料库.tests.test_client`。

**Spec:** 审核报告 `.tmp/stage4-daily-candidate/audit/归档盒-阶段4收口候选审核报告-2026-12-04.md`，对照 `/Users/ypjn/Documents/ChatGPT/trae/归档盒-项目设计/下一阶段开发/归档盒-Cursor-阶段4详细开发提示词.md` 的 U、R 和第 3 批界面要求。空间隔离（S）和版本搜索（V）审核已闭合，本计划不改它们。安装包、Windows 原生、exFAT、真实双机和真人试用仍是待实机，不在这三笔代码里假装完成。

## Global Constraints

- 上传和取回默认关闭。不要改 `library_trial_enabled` 的默认值，也不要在构造 `LibraryDialog` 时调用 `_start_watch`。
- `资料库/*.py` 不得出现 `归档盒源码`，也不得导入 `library_agent`。
- `归档盒源码/main.py` 不得出现字符串 `library_agent`。
- 禁止用 `os.replace` 把下载结果盖到用户给出的最终路径上。POSIX 发布用 `os.link`（目标已存在则失败）；Windows 用 `os.rename`。不能保证不覆盖时拒绝该目的地，不改已有字节。
- 只删除本次 `os.open(..., os.O_CREAT | os.O_EXCL | os.O_WRONLY)` 成功创建的那个临时文件。
- 命令行 `upload` 仍是用户明确发出的命令，普通文件可以发送。`.organizer` 段一律不发，包括 `upload_space` 扫到的整理记录。
- 草稿、复现脚本和截图留在 `.tmp/`。不要提交 `.tmp`。
- 提交只在对应任务的验证通过后做，且只在执行本计划时做。不要推送。

## Review Focus

- 两个取回同时写同一个最终路径：一个成功，另一个留下原文件或得到「未覆盖」；两边都不得截断 `目标.partial`。测在任务 2。
- 确认清单里第二个文件在发送前被改掉：第一个可以已经发出，第二个不发，结果 `stale=True`。测在任务 1。
- 用户执行命令行 `upload` 时，普通笔记仍发送，`.organizer/history.db` 不发送。测在任务 1。
- 内测关闭时选中冷列表一行：「取回选中文件」保持不可用，也不要变成默认按钮。测在任务 3。
- 不能硬链接的卷（exFAT）应拒绝发布且不留下成品。这台 Mac 没有这种卷，任务 2 只保留现有 `DestinationRefused` 路径，不写假绿测试；实机仍标待实机。

---

### Task 1: 确认摘要管到真正发出的那一次读取

**Files:**
- Modify: `资料库/client.py`（`upload_file`）
- Modify: `归档盒源码/library_agent.py`（`upload_local`，约 712–741 行）
- Modify: `归档盒源码/library_transfer.py`（`send_confirmed_manifest`，约 119–143 行）
- Test: `归档盒源码/tests/test_stage4_library_guards.py`

**Interfaces:**
- Consumes: 现有 `UploadManifest.included[].sha256`、`plan_file`、`_read_blocks`。`_read_blocks` 已有「读取期间文件变了，未上传」。
- Produces:
  - `LibraryClient.upload_file(path, *, node_id, parent_id="", name=None, excerpt=None, expected_sha256: str | None = None) -> CommitResult`
  - `upload_local(path, *, root, space_id, store, client, protected: bool = False, organize_busy: bool = False, dataset_id: str | None = None, expected_sha256: str | None = None, protected_paths: list[str] | None = None) -> bool`

- [x] **Step 1: Write the failing test**

在 `Stage4LibraryTests` 增加三则：

```python
def test_change_after_confirm_is_not_sent(self):
    # 清单按「确认正文」生成后，把 upload_file 包一层：
    # 第一次调用前把笔记改成「偷换正文\n」，再调用原来的 upload_file。
    # send_confirmed_manifest(..., ) 之后：
    # result.stale 为 True，result.sent 为空。
    # 服务端 GET 这个数据集节点，不存在，或 content 不是「偷换正文」的摘要。

def test_second_file_change_keeps_the_first_and_stops(self):
    # 两个文件都在确认清单里。上传第一份时不改；上传第二份前改掉第二份。
    # result.stale 为 True，result.sent 只有第一份路径。
    # 第二份的新正文没有出现在服务端节点上。

def test_upload_local_refuses_organizer_history(self):
    # 直接 upload_local(root 下的 .organizer/history.db)。
    # 返回 False。客户端 upload_file 调用次数为 0，本地 history.db 字节不变。
    # 同一客户端对普通「笔记.txt」不传 expected_sha256 时仍返回 True，
    # 服务端能读到这份正文。这守住命令行 upload 的现有入口。
```

- [x] **Step 2: Run test to verify it fails**

Run: `cd 归档盒源码 && python3 -m unittest tests.test_stage4_library_guards.Stage4LibraryTests.test_change_after_confirm_is_not_sent tests.test_stage4_library_guards.Stage4LibraryTests.test_second_file_change_keeps_the_first_and_stops tests.test_stage4_library_guards.Stage4LibraryTests.test_upload_local_refuses_organizer_history -v`

Expected: FAIL。当前 `send_confirmed_manifest` 把确认摘要比对完就调用不带 `expected_sha256` 的 `upload_local`，改过的正文会发出去；`upload_local` 会接收 `.organizer/history.db`。

- [x] **Step 3: Implement the gate**

`upload_file`：`plan_file` 之后、`POST /blocks/query` 之前，若 `expected_sha256` 不是 `None` 且 `planned.whole_sha256 != expected_sha256`，抛出 `LibraryError("读取期间文件变了，未上传")`。不要 PUT。

`upload_local`：在调用客户端之前，相对路径任一段是 `.organizer` 则返回 `False`。`protected_paths` 非空时，沿用 `library_transfer._exclude_reason` 的「在保护目录里」判断，命中则返回 `False`。把 `expected_sha256` 原样传给 `upload_file`。`LibraryError` 含「读取期间文件变了」时返回 `False`，不要当成已经上传。

`send_confirmed_manifest`：调用 `upload_local` 时传入 `expected_sha256=confirmed[item.rel]` 和 `protected_paths=protected`。返回 `False` 后若磁盘摘要已不等于确认摘要，返回 `SendResult(stale=True, sent=sent, failed=failed)`，不要把这个文件放进 `sent`。摘要仍相同则放进 `failed`。

命令行 `upload_space` 不传 `expected_sha256`，所以用户明确上传的普通文件行为不变；`.organizer` 拒绝在 `upload_local` 里，扫全空间时也生效。

- [x] **Step 4: Run test to verify it passes**

Run the Step 2 command. Expected: PASS。再跑 `cd 归档盒源码 && python3 -m unittest tests.test_stage4_library_guards tests.test_library_agent -q`。Expected: OK。

- [x] **Step 5: Commit**

```bash
git add 资料库/client.py 归档盒源码/library_agent.py 归档盒源码/library_transfer.py 归档盒源码/tests/test_stage4_library_guards.py
git commit -m "$(cat <<'EOF'
fix: 确认后的正文变了就不再上传

真正读取时核对已确认摘要，整理记录不进入资料库。

EOF
)"
```

### Task 2: 取回只删除自己独占创建的临时文件

**Files:**
- Modify: `资料库/client.py`（`download_content`，约 124–152 行）
- Modify: `归档盒源码/library_agent.py`（`retrieve_into`，约 253–281 行）
- Test: `资料库/tests/test_client.py`
- Test: `归档盒源码/tests/test_stage4_library_guards.py`

**Interfaces:**
- Consumes: 任务 1 不改变 `download_content` 的调用形状。`retrieve_into` 仍返回 `saved`、`pending`、`kept`、`refused`、`offline`、`failed`、`cancelled`。
- Produces: `download_content(self, content_id: str, dest: str) -> None` 行为变为：不写 `dest + ".partial"`；不 `os.replace` 到 `dest`；只删除本次 `O_EXCL` 创建的临时文件。

- [x] **Step 1: Write the failing test**

`资料库/tests/test_client.py`：

```python
def test_download_keeps_existing_partial_and_a_colliding_temp_name(self):
    # 上传 hello。dest 尚不存在。预先写入 dest + ".partial"，内容 b"keep-partial"。
    # 让 uuid 的第一次 hex 固定，并在目标目录预先放同名 .archivebox-{hex}.partial，内容 b"keep-temp"。
    # download_content 成功后：dest 字节是 hello；两份预先放的文件字节不变。
    # 再把 dest 换成 b"old" 后下载，仍抛 LibraryError，dest 仍是 b"old"，两份临时文件字节仍不变。

def test_two_downloads_do_not_clobber_one_dest(self):
    # 目标已是 b"old"。两次 download_content 都因内容不同失败。
    # dest 仍是 b"old"，dest + ".partial" 若测试开始时写入 b"keep"，结束时仍是 b"keep"。
```

`test_stage4_library_guards.py`：

```python
def test_retrieve_does_not_delete_a_preexisting_download_name(self):
    # 冷文件取回前，在目标目录放一个 .archivebox-fixed.download，字节 b"keep-name"。
    # 让 retrieve 使用的第一次临时名撞上它（补丁打在 client 的 uuid 上，或 retrieve 不再自己拼名）。
    # 取回成功后该文件仍是 b"keep-name"，最终正文在目标路径，摘要等于内容标识。
```

现有 `test_download_interrupt_leaves_no_dest` 继续要求失败后最终路径不存在，且 `dest + ".partial"` 不存在。预先 pre-create 的 `.partial` 由新测试保住；中断测试不要预先创建它。

- [x] **Step 2: Run test to verify it fails**

Run: `python3 -m unittest 资料库.tests.test_client.ClientTests.test_download_keeps_existing_partial_and_a_colliding_temp_name 资料库.tests.test_client.ClientTests.test_two_downloads_do_not_clobber_one_dest -v`

以及归档盒里的 `test_retrieve_does_not_delete_a_preexisting_download_name`。

Expected: FAIL。当前 `download_content` 用 `open(dest + ".partial", "wb")` 截断，并用 `os.replace` 发布。`retrieve_into` 的 `finally` 会 `os.remove` 它没有独占创建的暂存路径。

- [x] **Step 3: Implement exclusive download**

在 `download_content` 内：目标已存在且摘要相同则直接返回；摘要不同则抛 `LibraryError("目标已有不同内容，未覆盖")`，不打开 `dest + ".partial"`。临时文件用 `os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)`，名字是目标目录下 `.archivebox-{uuid}.partial`，最多试 8 个名字，撞上就换名字，不删除撞上的那个。写完并 `fsync` 后核对全文摘要等于 `content_id`。发布前再看一次最终路径：已存在则留下它，删掉自己这次创建的临时文件，摘要不同就抛「未覆盖」。发布用 POSIX `os.link`、Windows `os.rename`。`os.link` 因不支持硬链接失败时抛出明确错误，不改用会覆盖的 `os.replace`。`finally` 只在本次 `O_EXCL` 成功的路径仍存在、且不是最终路径时删除它。

`retrieve_into` 改为对最终路径调用 `download_content`，删掉自己拼接 `.download` 再在 `finally` 里 `os.remove` 的那段。发布成功后的回执逻辑保持不动。`place_file` 已有的独占暂存不要改行为。

- [x] **Step 4: Run test to verify it passes**

Run the new tests，再加上：

`python3 -m unittest 资料库.tests.test_client 资料库.tests.test_two_devices -q`

`cd 归档盒源码 && python3 -m unittest tests.test_stage4_library_guards tests.test_library_agent.LibraryAgentTests.test_open_cold_restores_bytes_and_records_the_open tests.test_library_agent.LibraryAgentTests.test_interrupted_open_leaves_no_file_and_no_open_row tests.test_library_agent.LibraryAgentTests.test_place_file_copies_onto_another_drive -q`

Expected: OK。`test_download_interrupt_leaves_no_dest` 仍通过。

- [x] **Step 5: Commit**

```bash
git add 资料库/client.py 归档盒源码/library_agent.py 资料库/tests/test_client.py 归档盒源码/tests/test_stage4_library_guards.py
git commit -m "$(cat <<'EOF'
fix: 取回不再动到不属于这次的临时文件

下载用独占暂存发布，已有目标和已有 .partial 保持原字节。

EOF
)"
```

### Task 3: 版本说明不指向不存在的时间，选中后取回成为主按钮

**Files:**
- Modify: `归档盒源码/library_desktop.py`（`_version_brief` 约 513–516 行；`__init__` 里 `cold_files`；`_refresh_status` 约 567–572 行）
- Test: `归档盒源码/tests/test_round_preview_library.py` 或 `tests/test_stage4_library_guards.py`（离屏，不新开截图任务）

**Interfaces:**
- Consumes: 任务 1、2 不改弹窗数据。冲突载荷仍然只有 `incumbent` 和 `incoming` 两个摘要。节点 JSON 仍然没有单独的设备名和修改时间。
- Produces: `_version_brief(self, client, title: str, content_id: str) -> str`，以及 `cold_files.currentItemChanged` 调用的 `_sync_primary_action(self) -> None`。

- [x] **Step 1: Write the failing test**

```python
def test_version_brief_does_not_point_at_a_missing_mtime(self):
    # 假客户端的内容接口返回 size，摘录返回一段文字。
    # _version_brief 的结果包含「设备和修改时间未随这一版单独记下」。
    # 结果里没有「见详情里的摘要」。

def test_selecting_a_cold_row_makes_restore_the_default(self):
    # 内测打开、已绑定、客户端在线。不要先调用 _refresh_status。
    # setCurrentRow 到一条冷文件后，btn_restore.isDefault() 为 True，
    # btn_upload.isDefault() 为 False，btn_restore.isEnabled() 为 True。

def test_restore_stays_disabled_when_trial_is_off(self):
    # 不设 ARCHIVEBOX_LIBRARY_TRIAL。选中冷列表一行后，
    # btn_restore.isEnabled() 为 False，isDefault() 为 False。
```

- [x] **Step 2: Run test to verify it fails**

Run those three tests. Expected: FAIL。当前文案是「修改时间见详情里的摘要」，而详情只有两段哈希。`setCurrentRow` 不会改默认按钮，要等 `_refresh_status`。

- [x] **Step 3: Implement the copy and the selection hook**

`_version_brief` 的固定句子改为：

`{title}：设备和修改时间未随这一版单独记下；{size}；{excerpt}`

不要写「见详情里的摘要」。大小和摘录仍来自内容接口和摘录接口。`_ask_conflict` 下面那行「摘要详情：现在的 {incumbent}；后到的 {incoming}」保持为哈希，不补造时间。

把 `_refresh_status` 里根据 `cold_files.currentItem()` 切换默认按钮的那段提成 `_sync_primary_action`。`_refresh_status` 末尾调用它。`cold_files.currentItemChanged` 也调用它，且不在这个槽里访问网络。内测未开、未绑定或正在传输时，取回不能变成默认按钮。

- [x] **Step 4: Run test to verify it passes**

Run the three new tests，然后：

`cd 归档盒源码 && QT_QPA_PLATFORM=offscreen python3 -m unittest tests.test_round_preview_library.LibraryDialogBlackBoxTests tests.test_stage4_library_guards tests.test_first_run_guide tests.test_library_agent -q`

`python3 -m unittest 资料库.tests.test_client -q`

Expected: OK。跳过只允许仍是 Windows NTFS 那一组；本计划的新测试不能跳过。

- [x] **Step 5: Commit**

```bash
git add 归档盒源码/library_desktop.py 归档盒源码/tests/test_round_preview_library.py 归档盒源码/tests/test_stage4_library_guards.py
git commit -m "$(cat <<'EOF'
fix: 版本弹窗不再指向不存在的修改时间

选中资料库记录后，取回成为当前主操作。

EOF
)"
```

只加入这一步真正改过的测试文件。
