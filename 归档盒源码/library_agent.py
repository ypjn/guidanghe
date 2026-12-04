"""放置代理。摘录写入索引并标冷之后，才删除本地正文。"""

from __future__ import annotations

import argparse
import errno
import os
import shutil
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
) -> bool:
    if not archive_allowed(path, root, protected=protected, organize_busy=organize_busy):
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


def place_file(src: str, dest: str) -> None:
    """把已校验的临时文件放到目标路径。跨盘时先复制到目标所在的盘，再改名。"""
    try:
        os.replace(src, dest)
        return
    except OSError as exc:
        if not _different_device(exc):
            raise
    partial = dest + ".partial"
    try:
        shutil.copyfile(src, partial)
        with open(partial, "rb+") as handle:
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(partial, dest)
    except Exception:
        if os.path.exists(partial):
            try:
                os.remove(partial)
            except OSError:
                pass
        raise
    if os.path.exists(partial):
        try:
            os.remove(partial)
        except OSError:
            pass
    os.remove(src)


def _different_device(exc: OSError) -> bool:
    if exc.errno == errno.EXDEV:
        return True
    return getattr(exc, "winerror", None) == 17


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
        if os.path.lexists(path):
            if os.path.islink(path) or not os.path.isfile(path) or sha256_file(path) != content_id:
                return False
        else:
            parent = os.path.dirname(path)
            if parent:
                os.makedirs(parent, exist_ok=True)
            place_file(temp, path)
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
        if change.op == "excerpt":
            try:
                _apply_excerpt_revision(client, store, space_id, generation, change)
            except (LibraryError, OSError):
                return RemoteSync(added, _merge_conflicts(pending, conflicts))
            continue
        try:
            name = _remote_rel_path(client, change)
        except (LibraryError, OSError):
            return RemoteSync(added, _merge_conflicts(pending, conflicts))
        if name is None:
            continue
        key = _path_key(name)
        if store.get_file(space_id, key) is not None:
            try:
                _remember_excerpt(
                    client, store, space_id, generation, name,
                    str((change.payload or {}).get("content_id") or ""))
            except (LibraryError, OSError):
                return RemoteSync(added, _merge_conflicts(pending, conflicts))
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
            try:
                _remember_excerpt(
                    client, store, space_id, generation, name,
                    str(change.payload.get("content_id") or ""))
            except (LibraryError, OSError):
                return RemoteSync(added, _merge_conflicts(pending, conflicts))
    merged = _merge_conflicts(pending, conflicts)
    try:
        save_pending_conflicts(merged)
    except OSError:
        return RemoteSync(added, merged)
    if last != since:
        save_cursor(last)
    return RemoteSync(added, merged)


def _apply_excerpt_revision(client, store, space_id: str, generation: int, change) -> None:
    content_id = str((change.payload or {}).get("content_id") or "")
    if not content_id:
        return
    try:
        node = client._json("GET", "/nodes/" + urllib.parse.quote(change.node_id, safe=""))
    except LibraryError as exc:
        if " -> 404 " in str(exc) or " -> 400 " in str(exc):
            return
        raise
    synthetic = type(change)(
        change.rev,
        change.node_id,
        "upsert",
        {
            "kind": "file",
            "name": node.get("name"),
            "parent_id": node.get("parent_id") or "",
            "content_id": content_id,
        },
    )
    name = _remote_rel_path(client, synthetic)
    if name is None:
        return
    row = store.get_file(space_id, _path_key(name))
    if row is None or row["content_sha256"] != content_id:
        return
    _remember_excerpt(client, store, space_id, generation, name, content_id)


def _remember_excerpt(client, store, space_id: str, generation: int, name: str, content_id: str) -> None:
    if not content_id:
        return
    row = store.get_file(space_id, _path_key(name))
    if row is None or row["content_sha256"] != content_id:
        return
    chunks = client.fetch_excerpt(content_id)
    text_chunks = _text_chunks(chunks)
    if not text_chunks:
        return
    from index_content import CONTENT_PARSER_VERSION

    written = store.replace_text(
        generation,
        space_id,
        row["file_id"],
        content_id,
        CONTENT_PARSER_VERSION,
        "complete",
        "",
        text_chunks,
    )
    if written != "written":
        return
    store.set_index_state(
        space_id, _path_key(name), "content", datetime.now().isoformat(timespec="seconds"))


def _text_chunks(chunks: list) -> list:
    from index_content import TextChunk

    found = []
    for item in chunks:
        if not isinstance(item, dict):
            continue
        text = item.get("text")
        location = item.get("location")
        position = item.get("position")
        if not isinstance(text, str) or not isinstance(location, str):
            continue
        if isinstance(position, bool) or not isinstance(position, int):
            continue
        found.append(TextChunk(position, location, text))
    return found


def _excerpt_chunks(extracted) -> list[dict] | None:
    if extracted.status not in _EXTRACTED or not extracted.chunks:
        return None
    chunks: list[dict] = []
    total = 0
    for chunk in extracted.chunks:
        room = 80000 - total
        if room <= 0 or len(chunks) >= 100:
            break
        text = str(chunk.text)[:room]
        chunks.append({
            "position": int(chunk.position),
            "location": str(chunk.location)[:80],
            "text": text,
        })
        total += len(text)
    return chunks or None


def upload_local(
    path: str,
    *,
    root: str,
    space_id: str,
    store,
    client,
    protected: bool = False,
    organize_busy: bool = False,
) -> bool:
    """把正文和摘录交给资料库。本地文件留在原地。"""
    if not archive_allowed(path, root, protected=protected, organize_busy=organize_busy):
        return False
    posix = _posix_rel(root, path)
    if posix is None or not os.path.isfile(path) or os.path.islink(path):
        return False
    extracted = extract_document(path, root)
    try:
        client.upload_file(
            path,
            node_id=directory_node_id(posix),
            name=posix,
            excerpt=_excerpt_chunks(extracted),
        )
    except (LibraryError, OSError):
        return False
    return os.path.exists(path)


def online_paths(store, space_id: str, root: str) -> list[str]:
    rows = store.conn.execute(
        "SELECT rel_path FROM files "
        "WHERE space_id = ? AND availability = 'online' AND present = 1",
        (space_id,),
    ).fetchall()
    paths: list[str] = []
    for row in rows:
        rel = row["rel_path"]
        if not isinstance(rel, str) or not rel:
            continue
        path = os.path.join(root, *rel.replace("\\", "/").split("/"))
        if _posix_rel(root, path) is None:
            continue
        if os.path.isfile(path) and not os.path.islink(path):
            paths.append(path)
    return paths


def upload_space(root: str, space_id: str, store, client, organize_busy: bool = False) -> list[str] | None:
    """连不上时返回 None，不删除本地文件。"""
    try:
        online = bool(client.probe())
    except (LibraryError, OSError):
        online = False
    if not online:
        return None
    done: list[str] = []
    for path in online_paths(store, space_id, root):
        if upload_local(
            path, root=root, space_id=space_id, store=store, client=client,
            organize_busy=organize_busy,
        ):
            done.append(path)
    return done


def consume_watch(
    watch,
    *,
    root: str,
    space_id: str,
    store,
    client,
    now: float | None = None,
    organize_busy: bool = False,
) -> list[str]:
    """变化满 10 秒后上传。删除不撤掉资料库里的正文。"""
    events, reconcile = watch.due(now)
    done: list[str] = []
    seen: set[str] = set()
    for path, kind in events:
        if kind != "changed" or path in seen:
            continue
        if upload_local(
            path, root=root, space_id=space_id, store=store, client=client,
            organize_busy=organize_busy,
        ):
            done.append(path)
            seen.add(path)
    if not reconcile:
        return done
    uploaded = upload_space(
        root, space_id, store, client, organize_busy=organize_busy)
    if uploaded is None:
        return done
    watch.mark_reconciled(now)
    for path in uploaded:
        if path not in seen:
            done.append(path)
            seen.add(path)
    return done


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

    upload = commands.add_parser("upload")
    upload.add_argument("--root", required=True)
    upload.add_argument("--space-id", required=True)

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
    if args.command == "upload":
        return _cli_upload(args.root, args.space_id)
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


def _cli_upload(root: str, space_id: str) -> int:
    from index_store import IndexStore

    try:
        client = agent_client()
    except LibraryError as exc:
        print(str(exc), file=sys.stderr)
        return 3
    store = IndexStore()
    try:
        done = upload_space(root, space_id, store, client)
    finally:
        store.close()
    if done is None:
        print("资料库暂时连不上。本地文件保持原样，不会删除。", file=sys.stderr)
        return 3
    for path in done:
        print(path)
    return 0 if done else 2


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
