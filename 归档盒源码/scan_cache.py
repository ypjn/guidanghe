"""扫描/正文增量缓存。

缓存放在整理空间的 `.organizer/scan_cache.json`，只记录本程序确认过的
文件身份、SHA-256 和正文摘录。再次扫描时，身份（dev/ino/size/mtime_ns）
完全一致的文件可以复用；新增、修改、删除、改名或身份读不出来的文件
一律重新处理。缓存损坏、版本不兼容或路径是符号链接时直接退回全量扫描。

缓存只用于加速扫描和预览，不替代执行前校验：执行器仍会用计划里的
source_sha256 与磁盘当前内容比对，变化或读不出的文件继续跳过。
"""

from __future__ import annotations

import hashlib
import json
import os
import secrets
import stat

CACHE_VERSION = 2
CACHE_FILENAME = "scan_cache.json"
ORGANIZER_DIR = ".organizer"

#: 正文解析规则变化时递增；旧缓存只丢正文，SHA-256 仍可复用。
TEXT_VERSION = 2


def cache_path(root: str) -> str:
    return os.path.join(os.path.abspath(root), ORGANIZER_DIR, CACHE_FILENAME)


def _root_real(root: str) -> str:
    return os.path.realpath(os.path.abspath(root))


def _inside_root(path: str, root: str) -> bool:
    real = os.path.realpath(path)
    root_real = _root_real(root)
    try:
        return os.path.commonpath([real, root_real]) == root_real
    except ValueError:
        return False


_REPARSE_POINT = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)
# 重解析点分两类：
# - 名称代理（Name Surrogate，标签的 0x20000000 位）：指向文件系统里的别处，
#   例如符号链接、联接点、WSL 符号链接（0xA000001D）。这些都算链接。
# - 非名称代理：如云盘占位符（OneDrive 按需文件，0x9000xxxx）、去重等，
#   只是本地元数据，文件内容仍在本路径下，不算链接。
_IO_REPARSE_TAG_SURROGATE = 0x20000000
_IO_REPARSE_TAG_SYMLINK = 0xA000000C
_IO_REPARSE_TAG_MOUNT_POINT = 0xA0000003


def _is_link_like(path: str) -> bool:
    """符号链接、联接点或其他名称代理重解析点都算链接；不存在的路径返回 False。"""
    if os.path.islink(path):
        return True
    is_junction = getattr(os.path, "isjunction", None)
    if is_junction is not None and is_junction(path):
        return True
    try:
        info = os.lstat(path)
    except FileNotFoundError:
        return False
    except OSError:
        return True
    attrs = getattr(info, "st_file_attributes", 0)
    if not attrs & _REPARSE_POINT:
        return False
    tag = getattr(info, "st_reparse_tag", None)
    if tag is None:
        # 无法读取标签时保守地视为链接，宁可不写缓存也不写到别处。
        return True
    if tag in (_IO_REPARSE_TAG_SYMLINK, _IO_REPARSE_TAG_MOUNT_POINT):
        return True
    return bool(tag & _IO_REPARSE_TAG_SURROGATE)


def _open_organizer(root: str):
    """安全打开 .organizer 目录，返回 (fd, 路径)。

    先拒绝符号链接、联接点和空间外路径，再用 O_NOFOLLOW 打开，并把打开后的
    inode 与当前 lstat 结果比对。即使调用方随后把 .organizer 换成空间外
    符号链接，后续写入也只会落在已打开的这个目录里。

    Windows 不能用 os.open 打开目录句柄，也不支持 dir_fd，此时返回
    (None, 路径)：调用方改用路径写入，写前写后都由 _verify_organizer 核对。
    """
    org = os.path.join(os.path.abspath(root), ORGANIZER_DIR)
    if _is_link_like(org):
        raise OSError("缓存目录是符号链接，未写入")
    if not os.path.isdir(org):
        raise OSError("缓存目录不是目录，未写入")
    if not _inside_root(org, root):
        raise OSError("缓存目录在整理空间外，未写入")
    if os.name == "nt":
        return None, org
    flags = os.O_RDONLY
    flags |= getattr(os, "O_DIRECTORY", 0)
    flags |= getattr(os, "O_NOFOLLOW", 0)
    fd = os.open(org, flags)
    try:
        opened = os.fstat(fd)
        current = os.lstat(org)
        if opened.st_dev != current.st_dev or opened.st_ino != current.st_ino:
            raise OSError("缓存目录在打开后被替换，未写入")
    except Exception:
        os.close(fd)
        raise
    return fd, org


def _verify_organizer(fd, org: str, root: str) -> None:
    """最终替换前再核对一次：目录仍在整理空间内、不是链接。

    POSIX 上还要求 fd 仍指向当前路径；Windows（fd 为 None）只能按路径核对。
    """
    if fd is None:
        if _is_link_like(org) or not os.path.isdir(org):
            raise OSError("缓存目录在写入前被替换，未写入")
    else:
        opened = os.fstat(fd)
        current = os.lstat(org)
        if (opened.st_dev != current.st_dev or opened.st_ino != current.st_ino
                or stat.S_ISLNK(current.st_mode)):
            raise OSError("缓存目录在写入前被替换，未写入")
    if not _inside_root(org, root):
        raise OSError("缓存目录在写入前离开整理空间，未写入")


_FILETIME_UNIX_EPOCH_100NS = 116444736000000000  # 1601-01-01 到 1970-01-01，单位 100 纳秒
_UINT64_MOD = 1 << 64


def _signed64(value) -> int:
    """Windows 的 st_dev/st_ino 是无符号 64 位，SQLite INTEGER 是有符号 64 位。
    小于 2^64 的值按双补码一一映射，比较和唯一性都不变。
    超过 64 位（Python 3.12+ 在 ReFS 等文件系统上可能出现 128 位文件号）时，
    取 SHA-256 前 8 字节作为稳定的 64 位代号。这是 2^-64 量级的近似：
    两个不同文件的代号碰撞后，还必须 size、mtime_ns、ctime_ns 全部相同，
    才会被误认为同一文件。该身份只用于复用缓存的正文和 SHA-256，
    执行前仍按 source_sha256 逐项核对，所以即使极端碰撞也不会误移动文件。"""
    value = int(value)
    if value < 0 or value >= _UINT64_MOD:
        # 负数或超过 64 位：不属于两种标准映射，改用哈希折叠
        raw = value.to_bytes((value.bit_length() + 8) // 8, "big", signed=True)
        digest = hashlib.sha256(raw).digest()
        return int.from_bytes(digest[:8], "little", signed=True)
    return value - _UINT64_MOD if value >= (1 << 63) else value


_FS_NAME_CACHE: dict = {}


_KERNEL32 = None


def _kernel32():
    """进程内只加载一次 kernel32；扫描时每个文件都会查询卷信息，不能每次都重新加载。"""
    global _KERNEL32
    if _KERNEL32 is None:
        import ctypes
        _KERNEL32 = ctypes.WinDLL("kernel32", use_last_error=True)
    return _KERNEL32


def _volume_mount_root(path: str) -> str:
    """返回 path 所在卷的挂载根（如 `C:\\`，或挂在文件夹下的 `C:\\mnt\\usb\\`）。读不到返回空串。"""
    import ctypes

    absolute = os.path.abspath(path)
    for size in (1024, 32768):  # MAX_PATH 通常够用；长路径失败时再用最大缓冲区重试
        buf = ctypes.create_unicode_buffer(size)
        if _kernel32().GetVolumePathNameW(absolute, buf, size):
            return buf.value
    return ""


def _volume_fs_name(path: str) -> str:
    """返回 path 所在卷的文件系统名（如 NTFS、FAT32、exFAT、ReFS）。

    以卷挂载根为准，所以挂在 NTFS 文件夹下的 FAT/exFAT 卷也能识别。
    只缓存成功的结果：一次临时失败（读不到）不会被进程缓存成「非 NTFS」。
    """
    import ctypes
    from ctypes import wintypes

    root = _volume_mount_root(path)
    if not root:
        return ""
    if root in _FS_NAME_CACHE:
        return _FS_NAME_CACHE[root]
    buf = ctypes.create_unicode_buffer(261)
    fs_buf = ctypes.create_unicode_buffer(261)
    serial = wintypes.DWORD()
    max_len = wintypes.DWORD()
    flags = wintypes.DWORD()
    kernel32 = _kernel32()
    ok = kernel32.GetVolumeInformationW(
        root, buf, 261, ctypes.byref(serial), ctypes.byref(max_len),
        ctypes.byref(flags), fs_buf, 261)
    if not ok or not fs_buf.value:
        return ""
    _FS_NAME_CACHE[root] = fs_buf.value
    return fs_buf.value


def _windows_change_time_ns(path: str):
    """读取 NTFS 的 ChangeTime（内容或元数据改动时更新，os.utime 无法还原）。

    Windows 上 os.stat 的 st_ctime 是创建时间，改写内容不会变化，不能用来判断
    文件是否改过。读不出（无权限、被独占锁定、文件系统不提供）返回 None，
    调用方按未命中处理，即回退为重新计算。
    """
    import ctypes
    from ctypes import wintypes

    class FileBasicInfo(ctypes.Structure):
        _fields_ = [
            ("CreationTime", ctypes.c_longlong),
            ("LastAccessTime", ctypes.c_longlong),
            ("LastWriteTime", ctypes.c_longlong),
            ("ChangeTime", ctypes.c_longlong),
            ("FileAttributes", wintypes.DWORD),
        ]

    generic_read = 0x80000000
    share_all = 0x00000007          # READ | WRITE | DELETE
    open_existing = 3
    open_reparse_point = 0x00200000  # 不跟随链接，读取链接自身
    file_basic_info_class = 0        # FILE_INFO_BY_HANDLE_CLASS::FileBasicInfo
    invalid_handle = ctypes.c_void_p(-1).value

    kernel32 = _kernel32()
    create_file = kernel32.CreateFileW
    create_file.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD,
                            ctypes.c_void_p, wintypes.DWORD, wintypes.DWORD,
                            ctypes.c_void_p]
    create_file.restype = ctypes.c_void_p
    get_info = kernel32.GetFileInformationByHandleEx
    get_info.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_void_p,
                         wintypes.DWORD]
    get_info.restype = wintypes.BOOL
    close_handle = kernel32.CloseHandle
    close_handle.argtypes = [ctypes.c_void_p]
    close_handle.restype = wintypes.BOOL

    handle = create_file(path, generic_read, share_all, None, open_existing,
                         open_reparse_point, None)
    if handle is None or handle == invalid_handle:
        return None
    try:
        info = FileBasicInfo()
        ok = get_info(handle, file_basic_info_class, ctypes.byref(info),
                      ctypes.sizeof(info))
        if not ok or not info.ChangeTime:
            return None
        # FILETIME 是 1601 年起的 100 纳秒计数：换算成 Unix 纪元的纳秒，
        # 与 st_mtime_ns 同一量纲，且在 SQLite INTEGER 范围内。
        return (int(info.ChangeTime) - _FILETIME_UNIX_EPOCH_100NS) * 100
    finally:
        close_handle(handle)


def file_identity(path: str):
    """读取普通文件的稳定身份；符号链接、目录、读失败都返回 None。

    ctime_ns：POSIX 为状态变更时间；Windows 为 NTFS ChangeTime。
    """
    try:
        info = os.lstat(path)
    except OSError:
        return None
    if not stat.S_ISREG(info.st_mode):
        return None
    if os.name == "nt":
        change_ns = _windows_change_time_ns(path)
        if change_ns is None:
            return None
        ctime_ns = change_ns
    else:
        ctime_ns = int(info.st_ctime_ns)
    return {
        "dev": _signed64(info.st_dev),
        "ino": _signed64(info.st_ino),
        "size": int(info.st_size),
        "mtime_ns": int(info.st_mtime_ns),
        "ctime_ns": ctime_ns,
    }


def cache_identity(path: str):
    """扫描缓存专用的身份：只在可靠的文件系统上返回，否则返回 None（调用方重算）。

    Windows 上只有 NTFS 的 ChangeTime 能可靠反映内容改动：FAT/exFAT 的
    ChangeTime 等于修改时间（2 秒精度），ReFS 等未验证。这些卷上不复用旧的
    正文和 SHA-256。索引、搜索等其他调用方仍用 file_identity，不受此限制。
    """
    if os.name == "nt":
        if _volume_fs_name(path) != "NTFS":
            return None
    return file_identity(path)


def identity_matches(record, current) -> bool:
    if not isinstance(record, dict) or not isinstance(current, dict):
        return False
    for key in ("dev", "ino", "size", "mtime_ns", "ctime_ns"):
        if record.get(key) != current.get(key):
            return False
    return True


def _valid_record(record) -> bool:
    if not isinstance(record, dict):
        return False
    for key in ("dev", "ino", "size", "mtime_ns", "ctime_ns"):
        if not isinstance(record.get(key), int):
            return False
    return True


def load(root: str):
    """返回 (files, note)。files 是 rel_path -> 记录；note 是回退原因。"""
    path = cache_path(root)
    if _is_link_like(path):
        return {}, "缓存是符号链接，已回退全量扫描"
    if not os.path.isfile(path):
        return {}, ""
    if not _inside_root(path, root):
        return {}, "缓存路径在整理空间外，已回退全量扫描"
    try:
        if os.path.getsize(path) > 64 * 1024 * 1024:
            return {}, "缓存过大，已回退全量扫描"
        with open(path, "r", encoding="utf-8", errors="surrogatepass") as handle:
            data = json.load(handle)
    except (OSError, ValueError):
        return {}, "缓存损坏，已回退全量扫描"
    if not isinstance(data, dict) or data.get("version") != CACHE_VERSION:
        return {}, "缓存版本不兼容，已回退全量扫描"
    raw = data.get("files")
    if not isinstance(raw, dict):
        return {}, "缓存格式不正确，已回退全量扫描"
    files = {}
    for rel, record in raw.items():
        if not isinstance(rel, str) or not _valid_record(record):
            continue
        item = dict(record)
        if data.get("text_version") != TEXT_VERSION:
            item.pop("text", None)
            item.pop("kind", None)
        files[rel] = item
    return files, ""


def save(root: str, files: dict) -> None:
    """原子写入缓存；写入前后都核对实际目录，绝不落到整理空间外。

    POSIX 用目录 fd 和 dir_fd 版本的 open/replace：临时文件与最终文件都只在
    已打开、已核对的 .organizer 目录里创建。若 .organizer 在检查后被换成
    符号链接或另一个目录，最终核对会失败，空间外文件保持原样。

    Windows 没有目录 fd，改用路径写入：创建临时文件前、替换前各核对一次
    （不是链接/联接点、在空间内）。两次核对之间仍有极小的竞争窗口；缓存只
    加速扫描，执行前仍按 SHA-256 逐项核验，不会因此误移动文件。
    """
    org_dir = os.path.join(os.path.abspath(root), ORGANIZER_DIR)
    try:
        os.mkdir(org_dir)
    except FileExistsError:
        pass
    fd, org = _open_organizer(root)
    temp_name = ""  # 临时文件名（相对 .organizer）；fd 为 None 时用路径写入
    try:
        final_path = os.path.join(org, CACHE_FILENAME)
        # 原有拒绝：缓存文件本身是符号链接时不写。
        if fd is not None:
            try:
                existing = os.stat(CACHE_FILENAME, dir_fd=fd,
                                   follow_symlinks=False)
                if stat.S_ISLNK(existing.st_mode):
                    raise OSError("缓存文件是符号链接，未写入")
            except FileNotFoundError:
                pass
        elif _is_link_like(final_path):
            raise OSError("缓存文件是符号链接，未写入")

        temp_name = f".scan_cache-{os.getpid()}-{secrets.token_hex(6)}.tmp"
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
        if fd is not None:
            tfd = os.open(temp_name, flags, 0o600, dir_fd=fd)
        else:
            # 路径写入：创建临时文件前先核对，避免目录已换成空间外联接点时落盘
            _verify_organizer(None, org, root)
            tfd = os.open(os.path.join(org, temp_name), flags, 0o600)
        payload = {
            "version": CACHE_VERSION,
            "text_version": TEXT_VERSION,
            "files": files,
        }
        # ensure_ascii=False 保持中文可读、体积约为 ASCII 转义的一半（大空间缓存不易超过上限）。
        # 文件名里的孤立代理字符（NTFS 允许）用 surrogatepass 编码，读取时用同样参数还原。
        text = json.dumps(payload, ensure_ascii=False, sort_keys=True)
        data = text.encode("utf-8", "surrogatepass")
        with os.fdopen(tfd, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())

        # 最终替换前再核对：fd 仍是当前 .organizer，且仍在整理空间内。
        _verify_organizer(fd, org, root)
        if fd is not None:
            os.replace(temp_name, CACHE_FILENAME,
                       src_dir_fd=fd, dst_dir_fd=fd)
        else:
            os.replace(os.path.join(org, temp_name), final_path)
        temp_name = ""
        if fd is not None:
            try:
                os.fsync(fd)
            except OSError:
                pass
        if not _inside_root(os.path.join(org, CACHE_FILENAME), root):
            # 理论上 dir_fd 已保证；若仍异常，明确失败而不是静默成功。
            raise OSError("缓存最终路径离开整理空间")
    finally:
        if temp_name:
            try:
                if fd is not None:
                    os.unlink(temp_name, dir_fd=fd)
                else:
                    os.unlink(os.path.join(org, temp_name))
            except OSError:
                pass
        if fd is not None:
            os.close(fd)


def entry(identity: dict, sha256: str = "", text: str | None = None,
          kind: str = "", note: str = "") -> dict:
    record = dict(identity)
    if sha256:
        record["sha256"] = sha256
    if text is not None:
        record["text"] = text
    if kind:
        record["kind"] = kind
    if note:
        record["note"] = note
    return record
