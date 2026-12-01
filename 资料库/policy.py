"""归档路径是否落在用户指定的空间里。"""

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
) -> bool:
    if protected or organize_busy:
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


def _is_drive_or_share_root(path: str) -> bool:
    text = path.replace("/", "\\") if os.name == "nt" else path
    if os.name == "nt":
        if text.startswith("\\\\"):
            parts = [part for part in text.split("\\") if part]
            return len(parts) <= 2
        return len(text) in {2, 3} and text[1:2] == ":"
    return text == "/" or text == os.sep
