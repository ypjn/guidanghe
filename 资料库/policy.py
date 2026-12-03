"""归档路径是否落在用户指定的空间里。手动保护前缀里的文件不能冷归档。"""

from __future__ import annotations

import os


def archive_root_allowed(archive_root: str) -> bool:
    """盘符根和用户主目录不能当作归档空间。"""
    if os.path.islink(archive_root) or not os.path.isdir(archive_root):
        return False
    real_root = os.path.realpath(archive_root)
    if _is_drive_or_share_root(real_root):
        return False
    try:
        home = os.path.realpath(os.path.expanduser("~"))
    except OSError:
        return True
    return os.path.normcase(real_root) != os.path.normcase(home)


def archive_allowed(
    path: str,
    archive_root: str,
    *,
    protected: bool,
    organize_busy: bool,
    protected_prefixes: list[str] | tuple[str, ...] | None = None,
) -> bool:
    if (protected or organize_busy
            or _under_protected_prefix(path, archive_root, protected_prefixes)):
        return False
    if os.path.islink(path) or os.path.islink(archive_root):
        return False
    if not os.path.isdir(archive_root) or not os.path.isfile(path):
        return False
    if not archive_root_allowed(archive_root):
        return False
    real_root = os.path.realpath(archive_root)
    real_file = os.path.realpath(path)
    if real_file == real_root:
        return False
    try:
        inside = os.path.commonpath([real_root, real_file]) == real_root
    except ValueError:
        return False
    return inside


def _under_protected_prefix(path: str, archive_root: str, prefixes) -> bool:
    """前缀来自手动保护目录。只读纳入索引也不能把这些文件冷归档。"""
    for prefix in prefixes or ():
        if isinstance(prefix, str) and _path_under_prefix(path, archive_root, prefix):
            return True
    return False


def _path_under_prefix(path: str, archive_root: str, prefix: str) -> bool:
    text = prefix.strip()
    if not text:
        return False
    if os.path.isabs(text):
        base = os.path.realpath(text) if os.path.exists(text) else os.path.abspath(text)
        target = os.path.realpath(path) if os.path.exists(path) else os.path.abspath(path)
        return _same_or_inside(base, target)
    rel = _rel_inside(path, archive_root)
    if rel is None:
        return False
    norm = text.replace("\\", "/").strip("/")
    if not norm or norm == "." or any(part in {"", ".", ".."} for part in norm.split("/")):
        return False
    return rel == norm or rel.startswith(norm + "/")


def _rel_inside(path: str, root: str) -> str | None:
    try:
        rel = os.path.relpath(os.path.abspath(path), os.path.abspath(root))
    except ValueError:
        return None
    if rel in {".", os.curdir} or rel == ".." or rel.startswith(".." + os.sep):
        return None
    return rel.replace("\\", "/")


def _same_or_inside(base: str, target: str) -> bool:
    base_key = os.path.normcase(os.path.normpath(base))
    target_key = os.path.normcase(os.path.normpath(target))
    try:
        return os.path.commonpath([base_key, target_key]) == base_key
    except ValueError:
        return False


def _is_drive_or_share_root(path: str) -> bool:
    text = path.replace("/", "\\") if os.name == "nt" else path
    if os.name == "nt":
        if text.startswith("\\\\"):
            parts = [part for part in text.split("\\") if part]
            return len(parts) <= 2
        return len(text) in {2, 3} and text[1:2] == ":"
    return text == "/" or text == os.sep
