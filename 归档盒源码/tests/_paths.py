"""测试里的路径比较助手。

产品按平台习惯生成相对路径：Windows 上是 `os.path.relpath` / `os.path.join`
给出的 `\\`，macOS/Linux 上是 `/`。测试里的期望值一直按 `/` 写。
断言前统一走 `rel()`，只归一测试侧，不改产品的输出格式。
"""

from __future__ import annotations

import copy
import os
import shutil
import subprocess
import tempfile

_SYMLINK_OK = None


def make_dir_link(target: str, link: str) -> str:
    """建一个指向目录的链接：优先符号链接，Windows 无权限时退回 junction。

    返回 "symlink" 或 "junction"。产品把 junction / 重解析点都当链接处理，
    所以无开发者模式时仍然能覆盖「不跟进链接」的语义。
    """
    try:
        os.symlink(target, link, target_is_directory=True)
        return "symlink"
    except OSError:
        if os.name != "nt":
            raise
    subprocess.run(f'cmd /c mklink /J "{link}" "{target}"', check=True,
                   capture_output=True)
    return "junction"


def symlinks_supported() -> bool:
    """当前机器能否创建符号链接（Windows 非管理员/未开开发者模式时不能）。"""
    global _SYMLINK_OK
    if _SYMLINK_OK is None:
        if os.name != "nt":
            _SYMLINK_OK = True
        else:
            probe = tempfile.mkdtemp(prefix="archivebox_symlink_probe_")
            try:
                target = os.path.join(probe, "target")
                os.mkdir(target)
                os.symlink(target, os.path.join(probe, "link"),
                           target_is_directory=True)
                _SYMLINK_OK = True
            except (OSError, NotImplementedError):
                _SYMLINK_OK = False
            finally:
                shutil.rmtree(probe, ignore_errors=True)
    return _SYMLINK_OK


def rel(value) -> str:
    """把路径统一成 `/` 分隔的字符串（Windows 的反斜杠转成正斜杠）。"""
    if value is None:          # 计划里 inner_path 之类字段允许为空
        return ""
    return os.fspath(value).replace("\\", "/")


def display(value) -> str:
    """界面上展示的相对路径：` / ` 与 `\\`、`/` 都还原成 `/` 再比较。"""
    return rel(str(value)).replace(" / ", "/")


def by_rel(items):
    """按相对路径建索引，返回**副本**，副本上的路径字段归一成 `/` 分隔。

    返回 `{rel_path: item}`。不能就地改原对象：计划条目与扫描结果共享
    `FileEntry`，改一个会影响同一个扫描结果后续再生成的计划。
    """
    out = {}
    for item in items:
        entry = copy.copy(item)
        file_obj = getattr(item, "file", None)
        if file_obj is not None:
            file_copy = copy.copy(file_obj)
            if isinstance(getattr(file_copy, "rel_path", None), str):
                file_copy.rel_path = rel(file_copy.rel_path)
            entry.file = file_copy
        for attr in ("target_rel_path", "target_dir_rel", "inner_path"):
            value = getattr(entry, attr, None)
            if isinstance(value, str) and value:
                setattr(entry, attr, rel(value))
        out[entry.file.rel_path] = entry
    return out


def _normalize_item(item):
    file_obj = getattr(item, "file", None)
    rel_path = getattr(file_obj, "rel_path", None)
    if isinstance(rel_path, str) and rel_path:
        file_obj.rel_path = rel(rel_path)
    for attr in ("target_rel_path", "target_dir_rel", "inner_path"):
        value = getattr(item, attr, None)
        if isinstance(value, str) and value:
            setattr(item, attr, rel(value))


def normalize_plan(plan):
    """把计划条目的相对路径统一成 `/` 分隔后返回（就地改测试里造出来的对象）。"""
    for item in getattr(plan, "items", None) or []:
        _normalize_item(item)
    return plan
