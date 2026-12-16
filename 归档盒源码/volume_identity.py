"""外置盘可靠卷身份。

盘符或挂载名不能单独证明是同一卷；优先使用 UUID/卷序列号，辅以 st_dev。
"""

from __future__ import annotations

import os
import re
import stat
import sys
from dataclasses import dataclass
from typing import Callable, Optional

# 测试夹具可注入：(规范化根路径) -> VolumeInfo
_PROBE_OVERRIDE: Optional[Callable[[str], Optional["VolumeInfo"]]] = None
# 同一进程里，某个 st_dev 已经读到过的卷 UUID。diskutil 偶发超时不再把身份退回目录名。
_UUID_BY_DEV: dict[int, str] = {}


@dataclass(frozen=True)
class VolumeInfo:
    volume_id: str
    filesystem: str
    dev: int
    label: str = ""


def set_probe_override(handler: Optional[Callable[[str], Optional[VolumeInfo]]]) -> None:
    global _PROBE_OVERRIDE
    _PROBE_OVERRIDE = handler


def probe_volume(path: str) -> Optional[VolumeInfo]:
    """读取路径所在卷的可靠身份。路径不存在时返回 None。"""
    root = os.path.realpath(os.path.abspath(os.path.expanduser(path)))
    if _PROBE_OVERRIDE is not None:
        custom = _PROBE_OVERRIDE(root)
        if custom is not None:
            return custom
    try:
        st = os.stat(root)
    except OSError:
        return None
    if not stat.S_ISDIR(st.st_mode):
        try:
            st = os.stat(os.path.dirname(root) or root)
        except OSError:
            return None
    dev = int(st.st_dev)
    filesystem = _filesystem_type(root)
    label = _volume_label(root)
    volume_id = _volume_id(root, dev, filesystem, label)
    if not volume_id:
        volume_id = f"dev:{dev}"
    return VolumeInfo(volume_id=volume_id, filesystem=filesystem or "", dev=dev, label=label)


def volumes_match(expected: str, current: Optional[VolumeInfo]) -> bool:
    if not expected:
        return current is not None
    if current is None:
        return False
    if expected == current.volume_id:
        return True
    # 登记时只留下目录名和 st_dev，稍后同一块设备读到 UUID。这是补上身份，不是换盘。
    # 已经记下的 UUID 读失败时不反过来认目录名，避免把没核对上的盘当成原盘。
    weak_dev = _weak_device(expected)
    if weak_dev is None or not current.volume_id.startswith("uuid:"):
        return False
    return current.dev == weak_dev


def _weak_device(volume_id: str) -> Optional[int]:
    if volume_id.startswith("dev:"):
        return _parse_dev(volume_id[4:])
    prefix = "label-dev:"
    if not volume_id.startswith(prefix):
        return None
    label, sep, dev = volume_id[len(prefix):].rpartition(":")
    if not sep or not label:
        return None
    return _parse_dev(dev)


def _parse_dev(text: str) -> Optional[int]:
    try:
        return int(text)
    except ValueError:
        return None


def identity_mismatch_message(expected: str, current: Optional[VolumeInfo], root: str) -> str:
    label = (current.label if current else "") or os.path.basename(root.rstrip(os.sep))
    return (
        f"路径仍指向「{label}」，但卷身份与登记时不一致（登记 {expected or '未知'}，"
        f"当前 {current.volume_id if current else '读不到'}）。"
        "不能当作同一外置盘打开，请核对后重新登记或改回正确路径。"
    )


def _volume_id(root: str, dev: int, filesystem: str, label: str) -> str:
    if os.name == "nt":
        serial, fs = _windows_volume_serial(root)
        if serial:
            return f"win:{serial}"
        if fs:
            filesystem = fs
    if sys.platform == "darwin":
        uuid = _macos_disk_uuid(root, dev)
        if uuid:
            return f"uuid:{uuid.lower()}"
    uuid = _linux_mount_uuid(dev)
    if uuid:
        return f"uuid:{uuid.lower()}"
    if label and dev:
        return f"label-dev:{label.casefold()}:{dev}"
    return f"dev:{dev}"


def _filesystem_type(path: str) -> str:
    if os.name == "nt":
        _, fs = _windows_volume_serial(path)
        return fs or ""
    if sys.platform == "darwin":
        try:
            import subprocess
            out = subprocess.run(
                ["stat", "-f", "%T", path],
                capture_output=True, text=True, timeout=2, check=False)
            text = (out.stdout or "").strip()
            return text if out.returncode == 0 else ""
        except Exception:
            return ""
    return _linux_filesystem_type(path)


def _windows_volume_root(path: str) -> str:
    """GetVolumeInformationW 需要盘符根，例如 G:\\，不能用子目录。"""
    abs_path = os.path.abspath(path)
    drive = os.path.splitdrive(abs_path)[0]
    if drive:
        return drive + "\\"
    if abs_path.endswith("\\"):
        return abs_path
    return abs_path + "\\"


def _volume_label(root: str) -> str:
    if sys.platform == "linux":
        return _linux_volume_label(root)
    if os.name == "nt":
        try:
            import ctypes
            rootp = _windows_volume_root(root)
            buf = ctypes.create_unicode_buffer(261)
            fs = ctypes.create_unicode_buffer(261)
            serial = ctypes.c_uint32()
            max_len = ctypes.c_uint32()
            flags = ctypes.c_uint32()
            ok = ctypes.windll.kernel32.GetVolumeInformationW(
                rootp, buf, len(buf), ctypes.byref(serial),
                ctypes.byref(max_len), ctypes.byref(flags), fs, len(fs))
            if ok:
                return (buf.value or "").strip()
        except Exception:
            pass
        return ""
    return os.path.basename(root.rstrip(os.sep))


def _windows_volume_serial(path: str) -> tuple[str, str]:
    try:
        import ctypes
        root = _windows_volume_root(path)
        serial = ctypes.c_uint32()
        fs = ctypes.create_unicode_buffer(261)
        ok = ctypes.windll.kernel32.GetVolumeInformationW(
            root, None, 0, ctypes.byref(serial), None, None, fs, len(fs))
        if not ok:
            return "", ""
        return f"{serial.value:08X}", (fs.value or "").strip()
    except Exception:
        return "", ""


def _macos_disk_uuid(root: str, dev: int) -> str:
    """用 diskutil 的 plist 读取卷 UUID，避免中文文案和子目录名。"""
    uuid = _macos_plist_uuid(root)
    if not uuid:
        device = _macos_df_device(root)
        if device and device != root:
            uuid = _macos_plist_uuid(device)
    if not uuid:
        uuid = _linux_mount_uuid(dev)
    if uuid:
        found = uuid.lower()
        _UUID_BY_DEV[dev] = found
        return found
    return _UUID_BY_DEV.get(dev, "")


def _macos_plist_uuid(target: str) -> str:
    try:
        import plistlib
        import subprocess
        out = subprocess.run(
            ["diskutil", "info", "-plist", target],
            capture_output=True, timeout=3, check=False)
        if out.returncode != 0 or not out.stdout:
            return ""
        data = plistlib.loads(out.stdout)
    except Exception:
        return ""
    if not isinstance(data, dict):
        return ""
    for key in ("VolumeUUID", "DiskUUID", "PartitionUUID"):
        value = str(data.get(key) or "").strip()
        if value and set(value) != {"0", "-"}:
            return value
    return ""


def _macos_df_device(path: str) -> str:
    try:
        import subprocess
        out = subprocess.run(
            ["df", "-P", path],
            capture_output=True, text=True, timeout=2, check=False)
        lines = [line for line in (out.stdout or "").splitlines() if line.strip()]
        if out.returncode != 0 or len(lines) < 2:
            return ""
        return lines[-1].split(maxsplit=1)[0]
    except Exception:
        return ""


def _linux_mount_uuid(dev: int) -> str:
    named = _disk_alias_name("/dev/disk/by-uuid", dev)
    if named:
        return named
    try:
        with open("/proc/self/mountinfo", "r", encoding="utf-8", errors="replace") as handle:
            for line in handle:
                # mountinfo: ... optional_fields - mount_point ... - source ...
                parts = line.split()
                if len(parts) < 5 or ":" not in parts[2]:
                    continue
                try:
                    major_s, minor_s = parts[2].split(":", 1)
                    line_dev = os.makedev(int(major_s), int(minor_s))
                except (TypeError, ValueError):
                    continue
                if line_dev != dev:
                    continue
                uuid = _uuid_from_mountinfo_parts(parts)
                if uuid:
                    return uuid
    except OSError:
        pass
    return ""


def _uuid_from_mountinfo_parts(parts: list[str]) -> str:
    for token in parts:
        if re.fullmatch(r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}", token):
            return token
        if token.startswith("UUID="):
            return token.split("=", 1)[1]
    dash = parts.index("-") if "-" in parts else -1
    if dash >= 0 and dash + 1 < len(parts):
        source = parts[dash + 1]
        m = re.search(r"UUID=([0-9a-fA-F-]+)", source)
        if m:
            return m.group(1)
    return ""


def _linux_volume_label(root: str) -> str:
    """卷标来自块设备，不用路径最后一段冒充。"""
    try:
        dev = int(os.stat(root).st_dev)
    except OSError:
        return ""
    return _disk_alias_name("/dev/disk/by-label", dev)


def _disk_alias_name(directory: str, dev: int) -> str:
    try:
        names = os.listdir(directory)
    except OSError:
        return ""
    for name in names:
        path = os.path.join(directory, name)
        try:
            st = os.stat(path)
        except OSError:
            continue
        if stat.S_ISBLK(st.st_mode) and int(st.st_rdev) == int(dev):
            return name
    return ""


def _fstype_from_mountinfo(dev: int) -> str:
    try:
        with open("/proc/self/mountinfo", "r", encoding="utf-8", errors="replace") as handle:
            for line in handle:
                parts = line.split()
                if "-" not in parts or len(parts) < 3 or ":" not in parts[2]:
                    continue
                dash = parts.index("-")
                if dash + 1 >= len(parts):
                    continue
                try:
                    major_s, minor_s = parts[2].split(":", 1)
                    line_dev = os.makedev(int(major_s), int(minor_s))
                except (TypeError, ValueError):
                    continue
                if line_dev == int(dev):
                    return parts[dash + 1]
    except OSError:
        return ""
    return ""


def _linux_filesystem_type(path: str) -> str:
    try:
        dev = int(os.stat(path).st_dev)
    except OSError:
        dev = None
    if dev is not None:
        found = _fstype_from_mountinfo(dev)
        if found:
            return found
    try:
        import subprocess
        out = subprocess.run(
            ["stat", "-f", "-c", "%T", path],
            capture_output=True, text=True, timeout=2, check=False)
        if out.returncode == 0:
            return (out.stdout or "").strip()
    except Exception:
        pass
    return ""