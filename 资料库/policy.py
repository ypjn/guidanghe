"""归档路径是否落在用户指定的空间里。"""

from __future__ import annotations

import os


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
    real_root = os.path.realpath(archive_root)
    real_file = os.path.realpath(path)
    if real_file == real_root:
        return False
    try:
        inside = os.path.commonpath([real_root, real_file]) == real_root
    except ValueError:
        return False
    return inside
