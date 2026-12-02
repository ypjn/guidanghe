# Linux 下一步

打开这份文档后按顺序做完。目录模式的代码已经在下面这个分支里，直接验收。

不做这些：穿透、FUSE、Linux 后缀占位、手机端、把网络写进 `归档盒源码/main.py`、Mac 安装包和公证。

## 现在做到哪

- 代码仓库：https://github.com/ypjn/guidanghe
- 分支：`product/desktop-finish-win`
- 提交：`851e780ed191ae30fcbec599372a524742ce6b5e`。该分支若已有更新的提交，用分支最新的，不要退回旧提交。
- 已有文件：`资料库/directory.py`、`资料库/tests/test_directory.py`
- 2026-12-01 在 Mac 上用 `127.0.0.1` 跑过第 2 步那组测试：46 项通过，其中 2 项 Windows junction 在非 Windows 上跳过。
- Windows 手册 D 和跨机冷归档写在该分支的 `docs/product-development/PROGRESS.md`。

规格仓库 `easton-liu/guidanghe` 只有这份说明，没有 `资料库/` 源码。验收在 GitHub 那个仓库里做。

## 1. 拿到代码

Python 3.11 或更高。先看 `python3 --version`。

当前目录已有 `资料库/directory.py`，并且当前分支是 `product/desktop-finish-win` 时，从第 2 步继续。否则：

```bash
git clone https://github.com/ypjn/guidanghe.git
cd guidanghe
git switch product/desktop-finish-win
```

`git rev-parse HEAD` 应是 `851e780ed191ae30fcbec599372a524742ce6b5e`，或该分支上比它新的提交。留在这个分支上。

## 2. 跑资料库测试

在仓库根目录：

```bash
python3 -m unittest \
  资料库.tests.test_safety \
  资料库.tests.test_policy \
  资料库.tests.test_blocks \
  资料库.tests.test_catalog \
  资料库.tests.test_inbox \
  资料库.tests.test_http \
  资料库.tests.test_client \
  资料库.tests.test_two_devices \
  资料库.tests.test_reach \
  资料库.tests.test_directory -v
```

通过的标准是进程退出码 0。只在 Windows 上才有意义的 junction 测试可以跳过。断言失败时，只改让这组测试在 Linux 上成立所必需的路径、换行或权限差异。上传、取回、冷归档的语义保持不变。

## 3. 跑放置代理、热度和安全根

在 `归档盒源码` 目录执行。这些测试会导入界面模块。本机没有 PySide6 时，在仓库外面建虚拟环境，只安装 PySide6，用来把测试导入进来。

```bash
cd 归档盒源码
QT_QPA_PLATFORM=offscreen python3 -m unittest \
  tests.test_library_agent \
  tests.test_library_heat \
  tests.test_safe_root \
  tests.test_product_packaging -v
```

通过的标准是退出码 0。Qt 依赖装不上时，第 2 步和第 4 步继续做，在第 5 步写明这一步没跑的原因。

## 4. 用目录命令走一遍本机回环

一个终端，在仓库根目录：

```bash
mkdir -p "$HOME/归档盒库-linux验收" "$HOME/归档盒空间-linux验收" "$HOME/归档盒状态-linux验收"
printf 'linux验收\n' > "$HOME/归档盒空间-linux验收/笔记.txt"
python3 -m 资料库.server --data "$HOME/归档盒库-linux验收" --host 127.0.0.1 --port 8787
```

另一个终端：

```bash
python3 -m 资料库.directory init \
  --base-url http://127.0.0.1:8787 \
  --root "$HOME/归档盒空间-linux验收" \
  --name linux \
  --state "$HOME/归档盒状态-linux验收"
python3 -m 资料库.directory upload 笔记.txt \
  --root "$HOME/归档盒空间-linux验收" \
  --state "$HOME/归档盒状态-linux验收"
python3 -m 资料库.directory status --state "$HOME/归档盒状态-linux验收"
python3 -m 资料库.directory fetch 笔记.txt \
  --dest "$HOME/笔记-取回.txt" \
  --root "$HOME/归档盒空间-linux验收" \
  --state "$HOME/归档盒状态-linux验收"
```

期望：`status` 打出 `通`，退出码 0；原目录里的 `笔记.txt` 还在；`$HOME/笔记-取回.txt` 的内容是 `linux验收`。然后停掉服务。`$HOME/归档盒库-linux验收` 留在本机，不提交。

## 5. 把结果写回代码仓库

第 2 步退出码是 0，并且第 4 步符合上面的期望时，在代码仓库的 `docs/product-development/PROGRESS.md` 末尾追加一节「Linux 目录模式验收」，写上日期、`uname -srm`、`python3 --version`、两组测试的退出码和跳过数量、回环四条命令的结果。

提交并推到 `product/desktop-finish-win`：

```bash
git add docs/product-development/PROGRESS.md
git commit -m "$(cat <<'EOF'
docs: 记下 Linux 上的资料库验收

EOF
)"
git push origin product/desktop-finish-win
```

有失败就停在失败的那一步。把报错记进同一节并标成未通过，然后推送。到此结束。
