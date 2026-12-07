"""预览表格里给普通用户看的短名字。

规则来自交接文档「文件名和位置」一节：

* 默认只显示文件名；
* 同名的文件补上「最短的可区分父目录」，例如
  ``课程资料/高数/笔记.pdf`` 和 ``项目/笔记.pdf`` 里的两个「笔记.pdf」，
  分别显示成 ``高数/笔记.pdf`` 和 ``项目/笔记.pdf``（只补到能分开为止）；
* 实在分不开（同一目录同名，理论上计划里不会出现）就退回相对路径。

这里只做显示，不参与任何文件操作。调用方用相对路径作 key 取回显示名。
"""

from __future__ import annotations

import os
from typing import Dict, Iterable, List, Sequence


def _parent_parts(rel_path: str) -> List[str]:
    normalized = str(rel_path or "").replace("\\", "/")
    parts = [part for part in normalized.split("/") if part]
    return parts[:-1]


def _suffix(parts: Sequence[str], depth: int):
    if depth <= 0 or depth > len(parts):
        return None
    return tuple(parts[-depth:])


def shortest_unique_names(rel_paths: Iterable[str]) -> Dict[str, str]:
    """把相对路径映射成「文件名 + 最短可区分父目录」。

    >>> names = shortest_unique_names([
    ...     "课程资料/高数/笔记.pdf",
    ...     "项目/笔记.pdf",
    ...     "随手记.txt",
    ... ])
    >>> names["随手记.txt"]
    '随手记.txt'
    >>> names["课程资料/高数/笔记.pdf"]
    '高数/笔记.pdf'
    """
    rel_list = [str(path or "") for path in rel_paths]
    by_basename: Dict[str, List[str]] = {}
    for rel in rel_list:
        base = os.path.basename(rel.replace("\\", "/"))
        by_basename.setdefault(base, []).append(rel)

    result: Dict[str, str] = {}
    for base, rels in by_basename.items():
        if len(rels) == 1:
            result[rels[0]] = base
            continue
        parents = {rel: _parent_parts(rel) for rel in rels}
        max_depth = max((len(parts) for parts in parents.values()), default=0)
        resolved: Dict[str, str] = {}
        for depth in range(1, max_depth + 1):
            for rel in rels:
                if rel in resolved:
                    continue
                mine = _suffix(parents[rel], depth)
                if mine is None:
                    continue
                unique = True
                for other in rels:
                    if other == rel:
                        continue
                    if _suffix(parents[other], depth) == mine:
                        unique = False
                        break
                if unique:
                    resolved[rel] = "/".join(list(mine) + [base])
            if len(resolved) == len(rels):
                break
        for rel in rels:
            result[rel] = resolved.get(rel) or rel.replace("\\", "/")
    return result


def wrap_path_for_tip(path: str, width: int = 56) -> str:
    """把长路径按分隔符折成几行，方便悬停提示里读完整路径。"""
    text = str(path or "")
    if not text:
        return ""
    if len(text) <= width:
        return text
    normalized = text.replace("\\", "/")
    separator = "/" if "/" in normalized else os.sep
    parts = normalized.split(separator)
    lines: List[str] = []
    current = ""
    for index, part in enumerate(parts):
        piece = part + (separator if index < len(parts) - 1 else "")
        if current and len(current) + len(piece) > width:
            lines.append(current)
            current = piece
        else:
            current += piece
    if current:
        lines.append(current)
    # 单段文件名过长时再硬折一次，避免提示超出屏幕。
    wrapped: List[str] = []
    for line in lines:
        while len(line) > width:
            wrapped.append(line[:width])
            line = line[width:]
        if line:
            wrapped.append(line)
    return "\n".join(wrapped)


__all__ = ["shortest_unique_names", "wrap_path_for_tip"]
