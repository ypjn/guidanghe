# Linux 侧记录（1.8.4-dev @ 7811838f）

## 结论

**没跑成**，原因是本机没有 Linux 运行时，不是产品失败。交接单第 7 段的三件事
（资料库容器 / POSIX 纯逻辑测试 / 桌面回归）都无法在本会话完成。

## 实测命令与结果

| 命令 | 结果 |
|---|---|
| `docker --version` / `Get-Command docker` | 不存在（没有 Docker Desktop / engine） |
| `wsl -l -v` | `Wsl/E_ACCESSDENIED`（0x80070005），本会话起不了 WSL 发行版 |
| `Get-Command python3` | 只有 `WindowsApps\python3.exe` 占位符（跳转 WSL 的存根，不是 Linux Python） |
| `Get-Command bash` | 只有 `WindowsApps\bash.exe` 占位符 |

因此：

- `docker build -f 资料库/Dockerfile -t archivebox-library:1.8.4-dev .` —— 未执行。
- `docker run --rm -p 8787:8787 ...` + `curl /health` —— 未执行。
- `python3 -m unittest discover -s 资料库/tests ...` —— 未在 Linux 执行。

## 可作为参考的旁证（不是 Linux 证据）

在 Windows 上跑纯逻辑测试：

```
python -m unittest discover -s 资料库/tests -p 'test_*.py'
Ran 49 tests in 48.704s
OK
```

49 个用例 0 失败，说明资料库的纯逻辑层没有平台专属依赖；但这不能替代 Linux 上的
容器/健康检查/POSIX 桌面回归。

## 要在 Linux 上真正可用，还差什么

1. **重命名原子性**：`executor._rename_no_replace` 只对 darwin 有原生实现，
   其他平台走 `("unsupported", ...)` 回落；Linux 需要基于 `renameat2(RENAME_NOREPLACE)`
   或 `link+unlink` 的实现。
2. **文件管理器集成**：macOS 用 Finder/`open`，Windows 用 Explorer；Linux 需要
   `xdg-open` / 文件管理器 D-Bus 分支（当前平台分支只覆盖 POSIX 兜底）。
3. **日志目录**：macOS 用 `~/Library/Logs`，Windows 用 `%LOCALAPPDATA%`；Linux 需要
   `XDG_STATE_HOME`/`XDG_CACHE_HOME` 分支。
4. **OCR**：macOS 走 Vision，Windows 走 WinRT；Linux 只能 rapidocr/onnxruntime，
   需要模型缓存目录与打包体积方案。
5. **打包格式**：当前只有 macOS `.app`/DMG 与 Windows 免安装 ZIP；Linux 需要
   AppImage/deb 或容器化交付。
6. 交接单 §7.3 的桌面回归本身也没跑；跑的话预计会先撞上「平台分支缺失」而不是
   「测试假设了 macOS/Windows」，需要先补上 1–3 才有意义。

## 建议

给一台能跑 Docker 的 Linux 机器（或在本机装 Docker Desktop + WSL2 并授权），
把 `资料库` 容器构建、`/health`、`49 tests` 三项补上即可关闭第 6 项交付物。
