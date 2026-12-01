# 归档盒独立复核（Windows 部分）

审查者：同一开发者自审（无独立执行者）。
日期：2026-11-22  
平台：Windows 11 家庭版 10.0.26200，Python 3.14.7 / PySide6 6.12.0  
分支：`product/desktop-finish-win`

## 固定候选

历史固定提交：`af1a5d21ffd1b75435adeef032b4b88198a7eb22`（1.8.1）。  
当前手册 D 包：提交 `d1fb3a97c16ad6fa3420a01a426a2cefecf6474e`，版本 1.8.3。  
Windows ZIP：`打包/dist/归档盒-1.8.3-windows-x64.zip`  
SHA-256：`3910b42f3c74c7e232be19c093fcc7fd8fa81cbf83f8d52701a4a523a487888f`

## 覆盖矩阵

| 项 | Windows | 说明 |
| --- | --- | --- |
| 备份 UI 入口 / 预览作废 / 取消 | 离屏通过 | `test_product_backup*.py` EXIT=0 |
| 卷序列号 / junction 越界 | 夹具通过 | `test_product_volume.py` EXIT=0 |
| 真盘登记→离线→重连 | 待测 | 等用户指定只读资料目录与可写测试目录 |
| 独立 ZIP 启动 / smoke-gui | 通过 | `归档盒.exe --product-acceptance smoke-gui` EXIT=0（1.8.3 复验） |
| 包内不写日志 / 不写 pyc | 通过 | 运行后包指纹不变；包根无 `启动日志.txt` |
| 包内资料库 | 通过 | `资料库/__init__.py`；`python -m 资料库.directory --help` |
| library_agent / 冷归档 unittest | 通过 | 本机 `127.0.0.1`；跨机等 Mac `:8787` |
| Mac DMG / 原生 | 未测 | 交 Mac 重打 1.8.3 |
| OCR 捆绑 | 未纳入便携核心包 | `requirements-windows-portable.txt` 仅 PySide6+pypdf |

## 成立问题与修复

| ID | 问题 | 复现 | 修复提交 |
| --- | --- | --- | --- |
| W1 | 备份无桌面入口，预览/校验不可取消 | UI 测试先失败再接入 | `292df56` |
| W2 | Windows 上 `/abs` 恢复路径未拒绝 | `test_validate_restore_paths` | `292df56` |
| W3 | 子目录卷标为空；junction 被索引跟随 | 真盘探测 + junction 测试 | `7e4424c` |
| W4 | 构建脚本 `python/` 与启动器 `runtime/` 不一致；embed 无 pip 仍调用 pip | 构建失败注入 | `af1a5d2` |
| W5 | 启动日志写包内，破坏指纹 | 运行前后对比 | `af1a5d2` |

## 原始命令（摘录）

```powershell
cd 归档盒源码
$env:QT_QPA_PLATFORM='offscreen'
..\.venv\Scripts\python.exe -m unittest discover -s tests -p 'test_product_backup*.py' -v
..\.venv\Scripts\python.exe -m unittest discover -s tests -p 'test_product_volume.py' -v
..\.venv\Scripts\python.exe -m unittest discover -s tests -p 'test_product_packaging.py' -v

powershell -File 打包/build_windows.ps1 `
  -PythonExe .venv\Scripts\python.exe `
  -GoExe 打包\_tools\go\bin\go.exe `
  -EmbedPythonZip 打包\_tools\python-3.14.0-embed-amd64.zip
```

## 未测边界

- 用户指定外置盘只读资料与安全弹出/重连
- 干净新用户账户、代码签名、高 DPI 手工点击
- Mac 端共享代码复验与 DMG（Task D）
