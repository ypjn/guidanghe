"""放置代理。摘录写入索引并标冷之后，才删除本地正文。"""

from __future__ import annotations

import argparse
import errno
import os
import shutil
import sys
import unicodedata
import urllib.parse
import uuid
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
    cursor_for_dataset,
    drop_receipt,
    load_cursor,
    load_pending_conflicts,
    opens_db_path,
    pending_receipt,
    record_open,
    remember_receipt,
    save_cursor,
    save_dataset_cursor,
    save_pending_conflicts,
)
from scanner import _is_junction, classify_type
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


class DestinationRefused(OSError):
    """目标卷不能在不覆盖已有文件的前提下完成提交。"""


def place_file(src: str, dest: str) -> None:
    """把已校验的临时文件独占提交到目标路径。已有目标或已有临时文件都保持原字节。"""
    if os.path.lexists(dest):
        raise FileExistsError(dest)
    parent = os.path.dirname(os.path.abspath(dest)) or "."
    os.makedirs(parent, exist_ok=True)
    fd, staging = _exclusive_staging(parent)
    published = False
    try:
        with os.fdopen(fd, "wb") as handle:
            with open(src, "rb") as incoming:
                shutil.copyfileobj(incoming, handle)
            handle.flush()
            os.fsync(handle.fileno())
        if os.path.lexists(dest):
            raise FileExistsError(dest)
        _publish_exclusive(staging, dest)
        published = not os.path.lexists(staging) or os.path.samefile(staging, dest) or os.path.lexists(dest)
    finally:
        if os.path.lexists(staging) and not _same_path(staging, dest):
            try:
                os.remove(staging)
            except OSError:
                pass
    if not published or not os.path.lexists(dest):
        raise OSError("没有把文件交到目标路径")
    os.remove(src)


def _same_path(left: str, right: str) -> bool:
    if not os.path.lexists(left) or not os.path.lexists(right):
        return False
    try:
        return os.path.samefile(left, right)
    except OSError:
        return os.path.abspath(left) == os.path.abspath(right)


def _exclusive_staging(directory: str) -> tuple[int, str]:
    flags = os.O_CREAT | os.O_EXCL | os.O_WRONLY
    for _ in range(8):
        path = os.path.join(directory, f".archivebox-{uuid.uuid4().hex}.partial")
        try:
            return os.open(path, flags, 0o600), path
        except FileExistsError:
            continue
    raise OSError("不能在目标文件夹建立独占的临时文件")


def _publish_exclusive(staging: str, dest: str) -> None:
    """禁止覆盖。POSIX 用硬链接，失败时不改名盖掉目标。Windows 的 rename 本身不覆盖。"""
    if os.path.lexists(dest):
        raise FileExistsError(dest)
    if os.name == "nt":
        os.rename(staging, dest)
        return
    try:
        os.link(staging, dest)
    except OSError as exc:
        if getattr(exc, "errno", None) == errno.EEXIST:
            raise FileExistsError(dest) from exc
        if getattr(exc, "errno", None) in {
            errno.EPERM, errno.ENOTSUP, errno.EOPNOTSUPP, getattr(errno, "ENOTSUP", 45),
        }:
            raise DestinationRefused(
                "这个卷不能在不覆盖的前提下提交文件，请另选目的地") from exc
        raise
    try:
        os.remove(staging)
    except OSError:
        pass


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
    content_id: str | None = None,
    dataset_id: str | None = None,
) -> bool:
    return retrieve_into(
        path, root=root, space_id=space_id, store=store, client=client,
        opened_at=opened_at, content_id=content_id, dataset_id=dataset_id,
    ) in {"saved", "pending"}


def retrieve_into(
    path: str,
    *,
    root: str,
    space_id: str,
    store,
    client,
    opened_at: str,
    content_id: str | None = None,
    dataset_id: str | None = None,
    cancel: list | None = None,
) -> str:
    """把确认过的版本写到目标路径。返回 saved、pending、kept、refused、offline、failed。"""
    if not _destination_inside(root, path):
        return "refused"
    posix = _posix_rel(root, path)
    spec = store.get_space(space_id)
    if posix is None or spec is None or os.path.realpath(spec.root) != os.path.realpath(root):
        return "failed"
    try:
        online = bool(client.probe())
    except (LibraryError, OSError):
        online = False
    if not online:
        return "offline"
    key = _path_key(posix)
    node_id = directory_node_id(posix, dataset_id)
    chosen = content_id
    if not chosen:
        try:
            node_id, chosen = _lookup_retrieval_target(
                client, store, space_id, key, posix, dataset_id)
        except (LibraryError, OSError):
            return "failed"
    if not isinstance(chosen, str) or chosen == "":
        return "failed"
    if os.path.lexists(path):
        if os.path.islink(path) or _is_junction(path) or not os.path.isfile(path):
            return "kept"
        try:
            same = sha256_file(path) == chosen
        except OSError:
            return "failed"
        if not same:
            return "kept"
        return _finish_receipt(
            path, node_id=node_id, content_id=chosen, key=key,
            space_id=space_id, store=store, client=client, opened_at=opened_at)
    if pending_receipt(path, chosen) and os.path.isfile(path):
        return _finish_receipt(
            path, node_id=node_id, content_id=chosen, key=key,
            space_id=space_id, store=store, client=client, opened_at=opened_at)
    if cancel and cancel[0]:
        return "cancelled"
    if not _destination_inside(root, path):
        return "refused"
    parent = os.path.dirname(path)
    if parent:
        os.makedirs(parent, exist_ok=True)
    if not _destination_inside(root, path):
        return "refused"
    staging = os.path.join(parent, f".archivebox-{uuid.uuid4().hex}.download")
    published = False
    try:
        client.download_content(chosen, staging)
        if sha256_file(staging) != chosen:
            return "failed"
        if os.path.lexists(path) or not _destination_inside(root, path):
            return "kept" if os.path.lexists(path) else "refused"
        _publish_exclusive(staging, path)
        published = True
    except FileExistsError:
        return "kept"
    except DestinationRefused:
        return "refused"
    except (LibraryError, OSError):
        return "failed"
    finally:
        if os.path.lexists(staging) and not _same_path(staging, path):
            try:
                os.remove(staging)
            except OSError:
                pass
    if not published:
        return "failed"
    return _finish_receipt(
        path, node_id=node_id, content_id=chosen, key=key,
        space_id=space_id, store=store, client=client, opened_at=opened_at)


def _lookup_retrieval_target(client, store, space_id: str, key: str, posix: str,
                              dataset_id: str | None) -> tuple[str, str]:
    """先找本数据集的版本。只有本空间索引里的旧摘要对得上时，才回退到旧标识。"""
    primary = directory_node_id(posix, dataset_id)

    def _read(node_id: str) -> dict | None:
        try:
            return client._json("GET", "/nodes/" + urllib.parse.quote(node_id, safe=""))
        except LibraryError as exc:
            if _node_is_gone(exc):
                return None
            raise

    node = _read(primary)
    content = str((node or {}).get("content_id") or "")
    if content:
        return primary, content
    if not dataset_id:
        return primary, ""
    row = store.get_file(space_id, key)
    expected = str(row["content_sha256"] or "") if row is not None else ""
    if not expected:
        return primary, ""
    legacy_id = directory_node_id(posix)
    legacy = _read(legacy_id)
    if str((legacy or {}).get("content_id") or "") == expected:
        return legacy_id, expected
    return primary, ""


def _finish_receipt(
    path: str,
    *,
    node_id: str,
    content_id: str,
    key: str,
    space_id: str,
    store,
    client,
    opened_at: str,
) -> str:
    try:
        if sha256_file(path) != content_id:
            return "failed"
    except OSError:
        return "failed"
    try:
        client._json(
            "POST",
            "/placements",
            {"device_id": client.device_id, "node_id": node_id, "state": "hot"},
        )
    except (LibraryError, OSError):
        try:
            remember_receipt(path, content_id, node_id)
        except OSError:
            pass
        return "pending"
    try:
        store.set_availability(
            space_id, key, "online", datetime.now().isoformat(timespec="seconds"))
        record_open(node_id, opened_at)
        drop_receipt(path, content_id)
    except OSError:
        try:
            remember_receipt(path, content_id, node_id)
        except OSError:
            pass
        return "pending"
    return "saved"


def _destination_inside(root: str, path: str) -> bool:
    """写之前再看真实目录。中间某级被换成空间外的链接时拒绝。"""
    try:
        if os.path.islink(root) or _is_junction(root) or not os.path.isdir(root):
            return False
        real_root = os.path.realpath(root)
        if os.path.islink(path) or _is_junction(path):
            return False
        cursor = os.path.dirname(os.path.abspath(path)) or real_root
        while cursor and not os.path.exists(cursor):
            parent = os.path.dirname(cursor)
            if parent == cursor:
                return False
            cursor = parent
        if os.path.islink(cursor) or _is_junction(cursor):
            return False
        real_cursor = os.path.realpath(cursor)
        if os.path.commonpath([real_root, real_cursor]) != real_root:
            return False
        rel = os.path.relpath(os.path.abspath(path), os.path.abspath(root))
    except (OSError, ValueError):
        return False
    return rel not in {".", ".."} and not rel.startswith(".." + os.sep)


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


def sync_remote(client, store, space_id: str, *, dataset_id: str | None = None,
                cancel: list | None = None) -> RemoteSync:
    """记下新增路径，并带回尚未选择的内容冲突。连不上或没应用完时不推进游标。"""
    since = cursor_for_dataset(dataset_id) if dataset_id else load_cursor()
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
    applied = since

    def _finish(stop: bool) -> RemoteSync:
        merged = _merge_conflicts(pending, conflicts)
        try:
            save_pending_conflicts(merged)
        except OSError:
            return RemoteSync(added, merged)
        if not stop and applied != since:
            if dataset_id:
                save_dataset_cursor(
                    dataset_id, applied, space_id=space_id, root=spec.root)
            else:
                save_cursor(applied)
        elif stop and applied != since:
            if dataset_id:
                save_dataset_cursor(
                    dataset_id, applied, space_id=space_id, root=spec.root)
            else:
                save_cursor(applied)
        return RemoteSync(added, merged)

    for change in changes:
        if cancel and cancel[0]:
            return _finish(True)
        try:
            if dataset_id and not _node_owned(client, change.node_id, dataset_id):
                applied = max(applied, int(change.rev))
                continue
            if change.op == "conflict":
                item = _conflict_item(change)
                if item is not None:
                    conflicts.append(item)
                applied = max(applied, int(change.rev))
                continue
            if change.op == "choose":
                _apply_chosen_version(client, store, space_id, generation, change)
                applied = max(applied, int(change.rev))
                continue
            if change.op == "excerpt":
                _apply_excerpt_revision(client, store, space_id, generation, change)
                applied = max(applied, int(change.rev))
                continue
            name = _remote_rel_path(client, change)
            if name is None:
                applied = max(applied, int(change.rev))
                continue
            if dataset_id and directory_node_id(name, dataset_id) != change.node_id:
                applied = max(applied, int(change.rev))
                continue
            _remember_remote_file(client, store, space_id, generation, name, change, added)
            applied = max(applied, int(change.rev))
        except (LibraryError, OSError):
            return _finish(True)
    return _finish(False)


def _node_owned(client, node_id: str, dataset_id: str) -> bool:
    name = _rel_from_node(client, node_id)
    if name is None:
        return False
    return directory_node_id(name, dataset_id) == node_id


def _rel_from_node(client, node_id: str) -> str | None:
    current = node_id
    parts: list[str] = []
    seen: set[str] = set()
    first = True
    while current:
        if current in seen or len(parts) > 16:
            return None
        seen.add(current)
        try:
            node = client._json(
                "GET", "/nodes/" + urllib.parse.quote(current, safe=""))
        except LibraryError as exc:
            if _node_is_gone(exc):
                return None
            raise
        parent = str(node.get("parent_id") or "")
        if first and not parent:
            return _safe_rel_name(node.get("name"))
        first = False
        segment = _one_segment(node.get("name"))
        if segment is None:
            return None
        parts.append(segment)
        current = parent
    parts.reverse()
    return "/".join(parts) if parts else None


def _apply_chosen_version(client, store, space_id: str, generation: int, change) -> None:
    content_id = str((change.payload or {}).get("content_id") or "")
    if not content_id:
        return
    name = _rel_from_node(client, change.node_id)
    if name is None:
        return
    _point_index_at_version(client, store, space_id, generation, name, content_id, change)


def _remember_remote_file(client, store, space_id, generation, name, change, added) -> None:
    key = _path_key(name)
    content_id = str((change.payload or {}).get("content_id") or "")
    row = store.get_file(space_id, key)
    if row is not None:
        if content_id and row["content_sha256"] != content_id:
            _point_index_at_version(
                client, store, space_id, generation, name, content_id, change)
        elif content_id:
            _remember_excerpt(client, store, space_id, generation, name, content_id)
        return
    now = datetime.now().isoformat(timespec="seconds")
    written = store.write_file(
        generation,
        {
            "file_id": _file_id(space_id, key),
            "space_id": space_id,
            "rel_path": name.replace("/", os.sep),
            "path_key": key,
            "name": name,
            "file_type": classify_type(name),
            "size": int((change.payload or {}).get("size") or 0),
            "mtime_ns": int((change.payload or {}).get("mtime_ns") or 0),
            "ctime_ns": 0,
            "dev": 0,
            "ino": 0,
            "content_sha256": content_id,
            "availability": "cold",
            "index_state": "metadata",
            "parser_version": 0,
            "indexed_at": now,
            "exclude_reason": "",
            "present": 1,
        },
    )
    if written == "written":
        added.append(name)
        if content_id:
            _install_excerpt(client, store, space_id, generation, name, content_id)


def _point_index_at_version(client, store, space_id, generation, name, content_id, change) -> None:
    """搜索和取回改挂到同一内容标识。不下载、不覆盖本机已有正文。"""
    key = _path_key(name)
    row = store.get_file(space_id, key)
    now = datetime.now().isoformat(timespec="seconds")
    if row is None:
        store.write_file(
            generation,
            {
                "file_id": _file_id(space_id, key),
                "space_id": space_id,
                "rel_path": name.replace("/", os.sep),
                "path_key": key,
                "name": name,
                "file_type": classify_type(name),
                "size": int((getattr(change, "payload", {}) or {}).get("size") or 0),
                "mtime_ns": int((getattr(change, "payload", {}) or {}).get("mtime_ns") or 0),
                "ctime_ns": 0,
                "dev": 0,
                "ino": 0,
                "content_sha256": content_id,
                "availability": "cold",
                "index_state": "metadata",
                "parser_version": 0,
                "indexed_at": now,
                "exclude_reason": "",
                "present": 1,
            },
        )
    else:
        store.set_content_sha(space_id, key, content_id, now)
    _install_excerpt(client, store, space_id, generation, name, content_id)


def _install_excerpt(client, store, space_id, generation, name, content_id) -> None:
    row = store.get_file(space_id, _path_key(name))
    if row is None:
        return
    chunks = client.fetch_excerpt(content_id)
    text_chunks = _text_chunks(chunks)
    from index_content import CONTENT_PARSER_VERSION

    now = datetime.now().isoformat(timespec="seconds")
    if not text_chunks:
        store.replace_text(
            generation, space_id, row["file_id"], content_id,
            CONTENT_PARSER_VERSION, "missing", "无摘录", [])
        store.set_index_state(space_id, _path_key(name), "pending", now)
        return
    written = store.replace_text(
        generation, space_id, row["file_id"], content_id,
        CONTENT_PARSER_VERSION, "complete", "", text_chunks)
    if written == "written":
        store.set_index_state(space_id, _path_key(name), "content", now)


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
    dataset_id: str | None = None,
    expected_sha256: str | None = None,
    protected_paths: list[str] | None = None,
) -> bool:
    """把正文和摘录交给资料库。本地文件留在原地。"""
    if not archive_allowed(path, root, protected=protected, organize_busy=organize_busy):
        return False
    if os.path.islink(path) or _is_junction(path):
        return False
    posix = _posix_rel(root, path)
    if posix is None or not os.path.isfile(path):
        return False
    if ".organizer" in posix.split("/"):
        return False
    if protected_paths:
        from library_transfer import _exclude_reason
        if _exclude_reason(root, path, protected_paths):
            return False
    extracted = extract_document(path, root)
    try:
        client.upload_file(
            path,
            node_id=directory_node_id(posix, dataset_id),
            name=posix,
            excerpt=_excerpt_chunks(extracted),
            expected_sha256=expected_sha256,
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
    """监视只清掉本地队列。打开、变化和重连都不会上传正文、摘录或文件清单。"""
    del root, space_id, store, client, organize_busy
    _events, reconcile = watch.due(now)
    if reconcile:
        watch.mark_reconciled(now)
    return []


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
