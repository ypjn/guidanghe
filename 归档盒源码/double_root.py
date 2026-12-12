"""双根整理（整理到已有文件夹）的校验与路径工具。

第二批第一切片：来源文件夹扫描、目标文件夹是另一个已授权的资料库，
两者必须在同一磁盘/卷上，且互不包含。这里只做纯路径与文件系统判定，
不移动、不创建任何文件。
"""

from __future__ import annotations

import os
from typing import Callable, Optional

from safe_root import unsafe_root_reason

_REAL_STAT = os.stat


def _real(path: str) -> str:
    """绝对化并解析符号链接；解析失败时退回绝对路径。"""
    try:
        return os.path.realpath(os.path.abspath(os.path.expanduser(path)))
    except (OSError, ValueError):
        return os.path.abspath(os.path.expanduser(path or ""))


def _key(path: str) -> str:
    return os.path.normcase(_real(path))


def _is_link_like(path: str) -> bool:
    """符号链接，或 Windows 的目录联接（junction）/其他重解析点。

    Windows 上 os.path.islink() 对 junction 返回 False，单看 islink 会漏掉
    「目标其实是个目录联接」的情况；这里沿用扫描器里的判定方式。
    """
    if os.path.islink(path):
        return True
    checker = getattr(os.path, "isjunction", None)
    if checker is not None:
        try:
            if checker(path):
                return True
        except OSError:
            pass
    try:
        st = os.lstat(path)
    except OSError:
        return False
    return getattr(st, "st_reparse_tag", 0) != 0


def same_volume(
    left: str, right: str,
    stat_fn: Optional[Callable[[str], object]] = None,
) -> bool:
    """两个路径是否在同一磁盘/卷上（按设备号判断，Windows 下为卷序列号）。

    stat_fn 可注入，便于测试跨卷分支而不需要真的挂第二块盘。
    """
    stat_func = stat_fn or _REAL_STAT
    try:
        return stat_func(left).st_dev == stat_func(right).st_dev
    except (OSError, ValueError, AttributeError):
        return False


def is_within(child: str, parent: str) -> bool:
    """child 是否等于 parent 或位于其下（按真实路径与大小写规则比较）。"""
    child_key = _key(child)
    parent_key = _key(parent).rstrip(os.sep) or os.sep
    if child_key == parent_key:
        return True
    return child_key.startswith(parent_key + os.sep)


def validate_destination(
    source_root: str,
    target_root: str,
    stat_fn: Optional[Callable[[str], object]] = None,
) -> str:
    """校验「整理到其他文件夹」的目标。空串=通过，否则是给用户看的中文原因。"""
    target_text = (target_root or "").strip()
    if not target_text:
        return "还没有选择整理后要放到的文件夹。"
    source_text = (source_root or "").strip()
    if not source_text:
        return "还没有选择来源文件夹。"

    target = os.path.abspath(os.path.expanduser(target_text))
    source = os.path.abspath(os.path.expanduser(source_text))

    if not os.path.isdir(target):
        return "这个目标文件夹现在打不开了。请确认它还在，或重新选一个。"
    if not os.path.isdir(source):
        return "来源文件夹现在打不开了。请返回重新选一个来源。"

    source_real = _real(source)
    target_real = _real(target)
    if os.path.normcase(source_real) == os.path.normcase(target_real):
        return "来源文件夹和目标文件夹是同一个。请另选一个目标资料库。"

    source_inside_target = is_within(source_real, target_real)
    target_inside_source = is_within(target_real, source_real)
    if target_inside_source:
        return (
            "目标文件夹在来源文件夹里面。这样整理会扫描到自己要移动的东西，"
            "请另选一个不重叠的资料库。"
        )
    if source_inside_target:
        return (
            "来源文件夹在目标文件夹里面。两边的范围重叠了，"
            "请另选一个不重叠的资料库（或把来源单独放出去再整理）。"
        )

    if _is_link_like(target):
        return (
            "目标文件夹本身是一个链接（或目录联接），容易指到别处。"
            "请选链接真正指向的那个文件夹。"
        )

    if not same_volume(source, target, stat_fn=stat_fn):
        return (
            "目标和来源不在同一个盘。文件都还在原处。\n\n"
            "请在来源所在的盘上另选一个文件夹，或者返回选择「分类整理到当前文件夹」。"
        )

    if not os.access(target, os.W_OK):
        return "目标文件夹不能写入（可能没有权限或磁盘只读）。请换一个资料库。"

    unsafe = unsafe_root_reason(target)
    if unsafe:
        return f"这个目标文件夹不能作为整理位置：{unsafe}"

    return ""


def destination_summary(source_root: str, target_root: str) -> str:
    """给预览和确认框用的一行双根说明。"""
    return f"来源：{source_root}\n整理到：{target_root}"
