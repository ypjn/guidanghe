"""Mac 放置代理。摘录写入索引并标冷之后，才删除本地正文。"""

from __future__ import annotations

import os
import sys
import unicodedata
import urllib.parse
from datetime import datetime

_HERE = os.path.dirname(os.path.abspath(__file__))
_REPO = os.path.dirname(_HERE)
if _HERE not in sys.path:
    sys.path.insert(0, _HERE)
if _REPO not in sys.path:
    sys.path.insert(0, _REPO)

from index_content import extract_document
from index_service import _file_id, _path_key
from library_state import load_cursor, opens_db_path, record_open, save_cursor
from scanner import classify_type
from 资料库.blocks import LibraryError
from 资料库.directory import directory_node_id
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
        client.upload_file(path, node_id=node_id)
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
            os.replace(temp, path)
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


def pull_remote(client, store, space_id: str) -> list[str]:
    """把别的设备已经提交的文件名记进本机索引。不下载正文。"""
    since = load_cursor()
    try:
        changes = client.pull(since)
    except (LibraryError, OSError):
        return []
    spec = store.get_space(space_id)
    if spec is None:
        return []
    generation = store.generation(space_id)
    added: list[str] = []
    last = since
    for change in changes:
        last = max(last, int(change.rev))
        name = _remote_file_name(change)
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
                "rel_path": name,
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
    if last != since:
        save_cursor(last)
    return added


def _remote_file_name(change) -> str | None:
    if change.op != "upsert":
        return None
    payload = change.payload or {}
    if payload.get("kind") != "file":
        return None
    if payload.get("parent_id"):
        return None
    name = payload.get("name")
    if not isinstance(name, str) or not name or "/" in name or "\\" in name or name in {".", ".."}:
        return None
    return name


def main(argv: list[str] | None = None) -> int:
    del argv
    return 0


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
