# 交接分支（Windows / Linux / macOS 文档互传）

这个分支**只放文档**，不放代码、截图、ZIP。用途是两端互传交接单和验收结果，
不用把整条代码分支搬来搬去。

## 内容

| 路径 | 说明 |
|---|---|
| `交接单/Windows-Linux-交接单.md` | 与代码分支 `codex/archivebox-ai-workbench` 的 `docs/handoff/Windows-Linux-交接单.md` 同源（含 Windows CI 九类红灯那节） |
| `验收/Windows验收回报.md` | Windows 侧按交接单第 9 节格式的回报 |
| `验收/W01-W26-验收清单.md` | 26 项逐条实际结果 + 结论 + 截图文件名 |
| `验收/问题清单.md` | P1–P8，含复现/期望/实际/判断 |
| `验收/卷身份记录.md` | C/D/G 卷身份前后一致记录 |
| `验收/volume_identity.json` | 卷身份原始探测结果 |
| `验收/Linux记录.md` | Linux 段未跑成的原因与差距清单 |

## 怎么取

```bash
git fetch origin handoff/win-linux
git checkout FETCH_HEAD -- 交接单 验收
# 或者只看某一份：
git show origin/handoff/win-linux:验收/问题清单.md
```

## 基线

- 代码基线：分支 `codex/archivebox-ai-workbench`，提交 `9e9528f0`
  （测试修复 `7811838f`、验收脚本兼容 `f9cc1f0b`、报告归档 `9e9528f0`）。
- 构建包：`归档盒-1.8.4-dev-windows-x64.zip`，275,346,998 B，
  SHA256 `05e3d3a6dac8b3b1b1943a8fe559d77951682686eecba6b23b3f15df6c932f6d`
  （包内 build_identity commit = `7811838f`）。
- 验收：`ACCEPT_OK`，18/18 检查通过；源码测试 81 文件 / 524 用例 / 0 失败。

## 约定

- 这里只更新**文字**；截图、ZIP、解压目录留在各自机器的 `.tmp/out/`，不入库。
- 谁更新了 `验收/`，在提交信息里写清日期与代码 commit，方便另一端对齐。
- 交接单本身仍以代码分支的 `docs/handoff/` 为准，这里是对外传递用的副本。
