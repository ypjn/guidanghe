"""放置代理。摘录写入索引并标冷之后，才删除本地正文。"""

from __future__ import annotations

import argparse
import hashlib
import os
import shutil
import stat
import sys
import unicodedata
import urllib.parse
from dataclasses import dataclass, field
from datetime import datetime

_HERE = os.path.dirname(os.path.abspath(__file__))
_REPO = os.path.dirname(_HERE)
if _HERE not in sys.path:
    sys.path.insert(0, _HERE)
if _REPO not in sys.path:
    sys.path.insert(0, _REPO)

from index_content import extract_document
from index_service import _file_id, _path_key
from library_state import (
    load_cursor,
    load_pending_conflicts,
    opens_db_path,
    record_open,
    save_cursor,
    save_pending_conflicts,
)
from scanner import classify_type
from scheme_store import app_data_dir
from 资料库.blocks import LibraryError
from 资料库.client import LibraryClient
from 资料库.directory import directory_node_id, main as directory_main
from 资料库.hashing import sha256_file
from 资料库.policy import archive_allowed

_EXTRACTED = {"complete", "partial"}


def archive_file(
    path: str,
    *,
    root: str,
    space_id: str,
    store,
    client,
    protected: bool = False,
    organize_busy: bool = False,
    protected_prefixes: list[str] | None = None,
) -> bool:
    prefixes = _protect_prefixes_for_archive(root, protected_prefixes)
    if prefixes is None or not archive_allowed(
        path, root, protected=protected, organize_busy=organize_busy,
        protected_prefixes=prefixes,
    ):
        return False
    posix = _posix_rel(root, path)
    spec = store.get_space(space_id)
    if posix is None or spec is None or os.path.realpath(spec.root) != os.path.realpath(root):
        return False
    key = _path_key(posix)
    row = store.get_file(space_id, key)
    if row is None:
        return False
    extracted = extract_document(path, root)
    if extracted.status not in _EXTRACTED or not extracted.chunks:
        return False
    written = store.replace_text(
        store.generation(space_id),
        space_id,
        row["file_id"],
        sha256_file(path),
        extracted.parser_version,
        extracted.status,
        extracted.reason,
        extracted.chunks,
    )
    if written == "superseded":
        return False
    node_id = directory_node_id(posix)
    try:
        client.upload_file(path, node_id=node_id, name=posix)
    except (LibraryError, OSError):
        return False
    now = datetime.now().isoformat(timespec="seconds")
    store.set_availability(space_id, key, "cold", now)
    if not client.archive_local(path, node_id=node_id, index_marked_cold=True):
        store.set_availability(space_id, key, "online", now)
        return False
    return True


def open_cold(
    path: str,
    *,
    root: str,
    space_id: str,
    store,
    client,
    opened_at: str,
) -> bool:
    posix = _posix_rel(root, path)
    spec = store.get_space(space_id)
    if posix is None or spec is None or os.path.realpath(spec.root) != os.path.realpath(root):
        return False
    if not _cold_target_inside(path, root):
        return False
    node_id = directory_node_id(posix)
    key = _path_key(posix)
    temp_dir = os.path.dirname(opens_db_path())
    os.makedirs(temp_dir, exist_ok=True)
    temp = os.path.join(temp_dir, node_id + ".download")
    try:
        node = client._json("GET", "/nodes/" + urllib.parse.quote(node_id, safe=""))
        content_id = node.get("content_id")
        if not isinstance(content_id, str) or content_id == "":
            return False
        client.download_content(content_id, temp)
        if not _cold_target_inside(path, root):
            return False
        if os.path.lexists(path):
            if os.path.islink(path) or not os.path.isfile(path) or sha256_file(path) != content_id:
                return False
        else:
            placed = _place_fresh_file(temp, path, root)
            if placed is None:
                return False
            try:
                current = os.lstat(path)
            except OSError:
                return False
            if (not stat.S_ISREG(current.st_mode)
                    or current.st_ino != placed[0]
                    or current.st_dev != placed[1]
                    or sha256_file(path) != content_id):
                return False
        if not _cold_target_inside(path, root) or os.path.islink(path):
            return False
        if sha256_file(path) != content_id:
            return False
        client._json(
            "POST",
            "/placements",
            {"device_id": client.device_id, "node_id": node_id, "state": "hot"},
        )
        store.set_availability(
            space_id, key, "online", datetime.now().isoformat(timespec="seconds"))
        record_open(node_id, opened_at)
        return True
    except (LibraryError, OSError):
        return False
    finally:
        if os.path.exists(temp):
            try:
                os.remove(temp)
            except OSError:
                pass


@dataclass
class RemoteSync:
    added: list[str] = field(default_factory=list)
    conflicts: list[dict] = field(default_factory=list)


def pull_remote(client, store, space_id: str) -> list[str]:
    """把别的设备已经提交的文件名记进本机索引。不下载正文。"""
    return sync_remote(client, store, space_id).added


def _merge_conflicts(saved: list[dict], fresh: list[dict]) -> list[dict]:
    by_node = {item["node_id"]: item for item in saved}
    for item in fresh:
        by_node[item["node_id"]] = item
    return list(by_node.values())


def sync_remote(client, store, space_id: str) -> RemoteSync:
    """记下新增路径，并带回尚未选择的内容冲突。连不上时不改游标。"""
    since = load_cursor()
    pending = load_pending_conflicts()
    try:
        changes = client.pull(since)
    except (LibraryError, OSError):
        return RemoteSync([], pending)
    spec = store.get_space(space_id)
    if spec is None:
        return RemoteSync([], pending)
    generation = store.generation(space_id)
    added: list[str] = []
    conflicts: list[dict] = []
    last = since
    for change in changes:
        last = max(last, int(change.rev))
        if change.op == "conflict":
            item = _conflict_item(change)
            if item is not None:
                conflicts.append(item)
            continue
        try:
            name = _remote_rel_path(client, change)
        except (LibraryError, OSError):
            return RemoteSync(added, _merge_conflicts(pending, conflicts))
        if name is None:
            continue
        key = _path_key(name)
        if store.get_file(space_id, key) is not None:
            continue
        written = store.write_file(
            generation,
            {
                "file_id": _file_id(space_id, key),
                "space_id": space_id,
                "rel_path": name.replace("/", os.sep),
                "path_key": key,
                "name": name,
                "file_type": classify_type(name),
                "size": int(change.payload.get("size") or 0),
                "mtime_ns": int(change.payload.get("mtime_ns") or 0),
                "ctime_ns": 0,
                "dev": 0,
                "ino": 0,
                "content_sha256": str(change.payload.get("content_id") or ""),
                "availability": "cold",
                "index_state": "metadata",
                "parser_version": 0,
                "indexed_at": datetime.now().isoformat(timespec="seconds"),
                "exclude_reason": "",
                "present": 1,
            },
        )
        if written == "written":
            added.append(name)
    merged = _merge_conflicts(pending, conflicts)
    try:
        save_pending_conflicts(merged)
    except OSError:
        return RemoteSync(added, merged)
    if last != since:
        save_cursor(last)
    return RemoteSync(added, merged)


def _conflict_item(change) -> dict | None:
    payload = change.payload or {}
    incumbent = payload.get("incumbent")
    incoming = payload.get("incoming")
    if not isinstance(incumbent, str) or not isinstance(incoming, str):
        return None
    if not incumbent or not incoming:
        return None
    return {
        "node_id": change.node_id,
        "incumbent": incumbent,
        "incoming": incoming,
    }


def _safe_rel_name(name: object) -> str | None:
    if not isinstance(name, str) or not name or name.startswith(("/", "\\")):
        return None
    parts = name.replace("\\", "/").split("/")
    if any(part in {"", ".", ".."} for part in parts):
        return None
    return "/".join(parts)


def _one_segment(name: object) -> str | None:
    if not isinstance(name, str) or not name or "/" in name or "\\" in name:
        return None
    if name in {".", ".."}:
        return None
    return name


def _node_is_gone(exc: LibraryError) -> bool:
    """节点不存在是永久无效。网络错误和 5xx 还要再拉一次。"""
    code = getattr(exc.__cause__, "code", None)
    if code in {400, 404}:
        return True
    text = str(exc)
    return " -> 400 " in text or " -> 404 " in text


def _remote_rel_path(client, change) -> str | None:
    """没有父节点时，名字可以是相对路径。有父节点时，每一段都不能再带斜杠。

    节点不存在、成环、超深返回 None。这次没读到节点时抛出，调用方不推进游标。
    """
    if change.op != "upsert":
        return None
    payload = change.payload or {}
    if payload.get("kind") != "file":
        return None
    parent = str(payload.get("parent_id") or "")
    if not parent:
        return _safe_rel_name(payload.get("name"))
    name = _one_segment(payload.get("name"))
    if name is None:
        return None
    parts = [name]
    seen: set[str] = set()
    while parent:
        if parent in seen or len(parts) >= 16:
            return None
        seen.add(parent)
        try:
            node = client._json(
                "GET", "/nodes/" + urllib.parse.quote(parent, safe=""))
        except LibraryError as exc:
            if _node_is_gone(exc):
                return None
            raise
        except OSError:
            raise
        segment = _one_segment(node.get("name"))
        if segment is None:
            return None
        parts.append(segment)
        parent = str(node.get("parent_id") or "")
    parts.reverse()
    return "/".join(parts)


def library_dir() -> str:
    path = os.path.join(app_data_dir(), "library")
    os.makedirs(path, exist_ok=True)
    return path


def agent_client() -> LibraryClient:
    state = library_dir()
    return LibraryClient.from_endpoint(
        os.path.join(state, "endpoint.json"),
        _load_device_id(os.path.join(state, "device.json")),
    )


def main(argv: list[str] | None = None) -> int:
    if argv is None:
        argv = sys.argv[1:]
    if not argv:
        return 0
    parser = argparse.ArgumentParser(prog="library_agent")
    commands = parser.add_subparsers(dest="command", required=True)

    init = commands.add_parser("init")
    init.add_argument("--base-url", required=True)
    init.add_argument("--root", required=True)
    init.add_argument("--name", required=True)

    commands.add_parser("status")

    pull = commands.add_parser("pull")
    pull.add_argument("--space-id", required=True)

    archive = commands.add_parser("archive")
    archive.add_argument("paths", nargs="+")
    archive.add_argument("--root", required=True)
    archive.add_argument("--space-id", required=True)
    archive.add_argument("--yes", action="store_true")

    open_cmd = commands.add_parser("open")
    open_cmd.add_argument("path")
    open_cmd.add_argument("--root", required=True)
    open_cmd.add_argument("--space-id", required=True)

    args = parser.parse_args(argv)
    if args.command == "init":
        return directory_main(
            [
                "init",
                "--base-url",
                args.base_url,
                "--root",
                args.root,
                "--name",
                args.name,
                "--state",
                library_dir(),
            ]
        )
    if args.command == "status":
        return directory_main(["status", "--state", library_dir()])
    if args.command == "pull":
        return _cli_pull(args.space_id)
    if args.command == "archive":
        return _cli_archive(args.paths, args.root, args.space_id, yes=args.yes)
    return _cli_open(args.path, args.root, args.space_id)


def _cli_pull(space_id: str) -> int:
    from index_store import IndexStore

    try:
        client = agent_client()
    except LibraryError as exc:
        print(str(exc), file=sys.stderr)
        return 3
    store = IndexStore()
    try:
        added = pull_remote(client, store, space_id)
    finally:
        store.close()
    for name in added:
        print(name)
    return 0


def _cli_archive(paths: list[str], root: str, space_id: str, *, yes: bool) -> int:
    from index_store import IndexStore
    from library_heat import archive_confirm_lines, archive_with_confirmation

    try:
        client = agent_client()
    except LibraryError as exc:
        print(str(exc), file=sys.stderr)
        return 3
    store = IndexStore()
    try:
        free = shutil.disk_usage(root).free

        def ask(candidates: list[str]) -> bool:
            if yes:
                return True
            print(archive_confirm_lines(candidates), end="")
            try:
                answer = input("确认归档？[y/N] ").strip().lower()
            except EOFError:
                return False
            return answer in {"y", "yes", "是"}

        done = archive_with_confirmation(
            paths,
            root=root,
            space_id=space_id,
            store=store,
            client=client,
            now=datetime.now(),
            ask=ask,
            free_bytes=free,
        )
    finally:
        store.close()
    for path in done:
        print(path)
    return 0 if done else 2


def _cli_open(path: str, root: str, space_id: str) -> int:
    from index_store import IndexStore

    try:
        client = agent_client()
    except LibraryError as exc:
        print(str(exc), file=sys.stderr)
        return 3
    store = IndexStore()
    try:
        ok = open_cold(
            path,
            root=root,
            space_id=space_id,
            store=store,
            client=client,
            opened_at=datetime.now().isoformat(timespec="seconds"),
        )
    finally:
        store.close()
    return 0 if ok else 2


def _load_device_id(path: str) -> str:
    import json
    import re

    try:
        with open(path, encoding="utf-8") as handle:
            payload = json.load(handle)
    except (OSError, json.JSONDecodeError, UnicodeError) as exc:
        raise LibraryError("读不到设备") from exc
    if not isinstance(payload, dict):
        raise LibraryError("设备文件无效")
    device_id = payload.get("device_id")
    if not isinstance(device_id, str) or re.fullmatch(r"[0-9a-f]{32}", device_id) is None:
        raise LibraryError("设备文件无效")
    return device_id


def _protect_prefixes_for_archive(root: str, extra: list[str] | None = None) -> list[str] | None:
    """合并手动保护目录。配置读不出来时返回 None，调用方不得冷归档。"""
    try:
        from protect_config import load_manual_protect
        loaded = list(load_manual_protect(root))
    except (OSError, ValueError, TypeError):
        return None
    merged = list(loaded)
    for item in extra or []:
        if isinstance(item, str) and item and item not in merged:
            merged.append(item)
    return merged


def _cold_target_inside(path: str, root: str) -> bool:
    """取回目标的父目录必须仍是整理空间里的真实目录，不能顺着链接写出去。"""
    rel = _posix_rel(root, path)
    if rel is None:
        return False
    parts = rel.split("/")
    if not parts or any(part in {"", ".", ".."} for part in parts):
        return False
    current = os.path.abspath(root)
    for part in parts[:-1]:
        current = os.path.join(current, part)
        try:
            if os.path.islink(current):
                return False
            if os.path.lexists(current) and (
                    not os.path.isdir(current) or not _same_tree(current, root)):
                return False
        except OSError:
            return False
    return True


def _same_tree(path: str, root: str) -> bool:
    try:
        real_root = os.path.normcase(os.path.realpath(root))
        real_path = os.path.normcase(os.path.realpath(path))
    except OSError:
        return False
    return real_path == real_root or real_path.startswith(real_root + os.sep)


def _place_fresh_file(temp: str, path: str, root: str) -> tuple[int, int] | None:
    """独占创建取回文件。父目录被换成链接、或目标刚被别人创建时，都不覆盖。"""
    rel = _posix_rel(root, path)
    if rel is None or not _cold_target_inside(path, root):
        return None
    parts = rel.split("/")
    if _dir_fd_place_supported():
        return _place_via_dir_fd(temp, root, parts)
    return _place_exclusive(temp, path, root, parts)


def _dir_fd_place_supported() -> bool:
    return (
        hasattr(os, "O_NOFOLLOW")
        and hasattr(os, "O_DIRECTORY")
        and os.open in os.supports_dir_fd
        and os.mkdir in os.supports_dir_fd
        and os.unlink in os.supports_dir_fd
        and os.lstat in os.supports_dir_fd
    )


def _place_via_dir_fd(temp: str, root: str, parts: list[str]) -> tuple[int, int] | None:
    """从整理空间根逐级打开，不跟随符号链接，再独占创建最后一段。"""
    nofollow = os.O_NOFOLLOW
    binary = getattr(os, "O_BINARY", 0)
    try:
        dir_fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY)
    except OSError:
        return None
    opened = [dir_fd]
    try:
        try:
            root_st = os.stat(root)
        except OSError:
            return None
        got = os.fstat(dir_fd)
        if got.st_ino != root_st.st_ino or got.st_dev != root_st.st_dev:
            return None
        for part in parts[:-1]:
            next_fd = _open_or_mkdir(dir_fd, part)
            if next_fd is None:
                return None
            opened.append(next_fd)
            dir_fd = next_fd
        return _write_exclusive(temp, parts[-1], dir_fd, nofollow | binary)
    finally:
        for fd in reversed(opened):
            try:
                os.close(fd)
            except OSError:
                pass


def _open_or_mkdir(dir_fd: int, name: str) -> int | None:
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    try:
        return os.open(name, flags, dir_fd=dir_fd)
    except FileNotFoundError:
        pass
    except OSError:
        return None
    try:
        os.mkdir(name, dir_fd=dir_fd)
    except FileExistsError:
        pass
    except OSError:
        return None
    try:
        return os.open(name, flags, dir_fd=dir_fd)
    except OSError:
        return None


def _place_exclusive(
    temp: str, path: str, root: str, parts: list[str],
) -> tuple[int, int] | None:
    """没有目录句柄时，逐级建真实目录并用独占创建，避免 os.replace 覆盖。"""
    current = os.path.abspath(root)
    for part in parts[:-1]:
        current = os.path.join(current, part)
        try:
            if os.path.islink(current):
                return None
            if not os.path.exists(current):
                os.mkdir(current)
            if (os.path.islink(current) or not os.path.isdir(current)
                    or not _same_tree(current, root)):
                return None
        except OSError:
            return None
    if not _cold_target_inside(path, root):
        return None
    binary = getattr(os, "O_BINARY", 0)
    nofollow = getattr(os, "O_NOFOLLOW", 0)
    placed = _write_exclusive(temp, path, None, nofollow | binary)
    if placed is None:
        return None
    try:
        current_st = os.lstat(path)
    except OSError:
        return None
    if (current_st.st_ino != placed[0] or current_st.st_dev != placed[1]
            or not _same_tree(path, root)):
        _unlink_path_if_ours(path, placed[0], placed[1])
        return None
    return placed


def _write_exclusive(
    temp: str, name: str, dir_fd: int | None, extra_flags: int,
) -> tuple[int, int] | None:
    out_fd = -1
    ino = -1
    dev = -1
    try:
        out_fd = os.open(
            name,
            os.O_RDWR | os.O_CREAT | os.O_EXCL | extra_flags,
            0o600,
            dir_fd=dir_fd,
        )
        current = os.fstat(out_fd)
        ino = current.st_ino
        dev = current.st_dev
        if not stat.S_ISREG(current.st_mode):
            raise OSError("不是普通文件")
        _copy_file_to_fd(temp, out_fd)
        os.fsync(out_fd)
        os.lseek(out_fd, 0, os.SEEK_SET)
        if _sha256_fd(out_fd) != sha256_file(temp):
            raise OSError("取回内容不一致")
        try:
            os.fchmod(out_fd, stat.S_IMODE(os.stat(temp).st_mode) or 0o600)
        except (AttributeError, OSError):
            pass
        return ino, dev
    except OSError:
        if dir_fd is None:
            if ino >= 0:
                _unlink_path_if_ours(name, ino, dev)
        elif ino >= 0:
            _unlink_name_if_ours(dir_fd, name, ino, dev)
        return None
    finally:
        if out_fd >= 0:
            try:
                os.close(out_fd)
            except OSError:
                pass


def _copy_file_to_fd(src: str, fd: int) -> None:
    with open(src, "rb") as handle:
        while True:
            chunk = handle.read(1024 * 1024)
            if not chunk:
                break
            view = memoryview(chunk)
            while view:
                written = os.write(fd, view)
                if written <= 0:
                    raise OSError("写入不完整")
                view = view[written:]


def _sha256_fd(fd: int) -> str:
    digest = hashlib.sha256()
    while True:
        chunk = os.read(fd, 1024 * 1024)
        if not chunk:
            break
        digest.update(chunk)
    return digest.hexdigest()


def _unlink_name_if_ours(dir_fd: int, name: str, ino: int, dev: int) -> None:
    try:
        current = os.lstat(name, dir_fd=dir_fd)
    except OSError:
        return
    if current.st_ino != ino or current.st_dev != dev:
        return
    try:
        os.unlink(name, dir_fd=dir_fd)
    except OSError:
        pass


def _unlink_path_if_ours(path: str, ino: int, dev: int) -> None:
    try:
        current = os.lstat(path)
    except OSError:
        return
    if current.st_ino != ino or current.st_dev != dev:
        return
    try:
        os.unlink(path)
    except OSError:
        pass


def _posix_rel(root: str, path: str) -> str | None:
    try:
        rel = os.path.relpath(os.path.abspath(path), os.path.abspath(root))
    except ValueError:
        return None
    if rel in {".", os.curdir} or rel == ".." or rel.startswith(".." + os.sep):
        return None
    posix = unicodedata.normalize("NFC", rel.replace("\\", "/"))
    if not posix or posix.startswith("../") or "/../" in posix:
        return None
    return posix


if __name__ == "__main__":
    raise SystemExit(main())
