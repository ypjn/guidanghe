"""指定一个归档目录，用资料库协议上传、查看连通和取回。"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import urllib.error
import urllib.parse
import urllib.request
import uuid
from pathlib import PurePosixPath

from 资料库.blocks import LibraryError
from 资料库.client import LibraryClient
from 资料库.endpoint import save_endpoint
from 资料库.policy import archive_allowed, archive_root_allowed

_DEVICE_ID = re.compile(r"^[0-9a-f]{32}$")


class _Offline(Exception):
    pass


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="资料库.directory")
    commands = parser.add_subparsers(dest="command", required=True)

    init = commands.add_parser("init")
    init.add_argument("--base-url", required=True)
    init.add_argument("--root", required=True)
    init.add_argument("--name", required=True)
    init.add_argument("--state", required=True)

    upload = commands.add_parser("upload")
    upload.add_argument("path")
    upload.add_argument("--root", required=True)
    upload.add_argument("--state", required=True)

    fetch = commands.add_parser("fetch")
    fetch.add_argument("path")
    fetch.add_argument("--dest", required=True)
    fetch.add_argument("--root", required=True)
    fetch.add_argument("--state", required=True)

    status = commands.add_parser("status")
    status.add_argument("--state", required=True)

    args = parser.parse_args(argv)
    if args.command == "init":
        return _init(args.base_url, args.root, args.name, args.state)
    if args.command == "upload":
        return _upload(args.path, args.root, args.state)
    if args.command == "fetch":
        return _fetch(args.path, args.dest, args.root, args.state)
    return _status(args.state)


def _init(base_url: str, root: str, name: str, state: str) -> int:
    if not _real_directory(root):
        print("归档目录不存在", file=sys.stderr)
        return 2
    if not archive_root_allowed(root):
        print("路径不能进入归档", file=sys.stderr)
        return 2
    if name == "":
        print("缺少设备名", file=sys.stderr)
        return 2
    try:
        canonical = save_endpoint(os.path.join(state, "endpoint.json"), base_url)
    except LibraryError as exc:
        print(str(exc), file=sys.stderr)
        return 2
    device_path = os.path.join(state, "device.json")
    if os.path.exists(device_path):
        return 0
    try:
        device_id = _register(canonical, name)
        _save_device(device_path, device_id, name)
    except _Offline as exc:
        print(str(exc), file=sys.stderr)
        return 3
    except (LibraryError, OSError) as exc:
        print(str(exc), file=sys.stderr)
        return 2
    return 0


def _upload(rel: str, root: str, state: str) -> int:
    if not _real_directory(root):
        print("归档目录不存在", file=sys.stderr)
        return 2
    located = _locate(root, rel)
    if located is None:
        print("路径不能进入归档", file=sys.stderr)
        return 2
    path, posix = located
    if not archive_allowed(path, root, protected=False, organize_busy=False):
        print("路径不能进入归档", file=sys.stderr)
        return 2
    try:
        client = _client(state)
        result = client.upload_file(path, node_id=_node_id(posix), name=posix)
    except LibraryError as exc:
        print(str(exc), file=sys.stderr)
        return 3 if _caused_by_offline(exc) else 2
    except OSError as exc:
        print(str(exc), file=sys.stderr)
        return 2
    print(result.content_id)
    return 0


def _fetch(rel: str, dest: str, root: str, state: str) -> int:
    if not _real_directory(root):
        print("归档目录不存在", file=sys.stderr)
        return 2
    posix = _relative_posix(rel)
    if posix is None:
        print("路径不能进入归档", file=sys.stderr)
        return 2
    try:
        client = _client(state)
        node = client._json("GET", "/nodes/" + urllib.parse.quote(_node_id(posix), safe=""))
        content_id = node.get("content_id")
        if not isinstance(content_id, str) or content_id == "":
            raise LibraryError("节点没有正文")
        client.download_content(content_id, dest)
    except LibraryError as exc:
        print(str(exc), file=sys.stderr)
        return 3 if _caused_by_offline(exc) else 2
    except OSError as exc:
        print(str(exc), file=sys.stderr)
        return 2
    return 0


def _status(state: str) -> int:
    try:
        client = _client(state)
    except (LibraryError, OSError, json.JSONDecodeError):
        print("不通")
        return 3
    if client.probe():
        print("通")
        return 0
    print("不通")
    return 3


def _register(base: str, name: str) -> str:
    request = urllib.request.Request(
        base + "/devices",
        data=json.dumps({"name": name}).encode("utf-8"),
        headers={"Content-Type": "application/json; charset=utf-8"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=15) as response:
            body = json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        try:
            detail = exc.read()
        finally:
            exc.close()
        raise LibraryError(f"POST /devices -> {exc.code} {detail[:200]!r}") from exc
    except urllib.error.URLError as exc:
        raise _Offline(str(exc.reason)) from exc
    except (TimeoutError, ConnectionError, OSError) as exc:
        raise _Offline(str(exc)) from exc
    except (UnicodeError, json.JSONDecodeError) as exc:
        raise LibraryError("设备注册失败") from exc
    if not isinstance(body, dict):
        raise LibraryError("设备注册失败")
    device_id = body.get("device_id")
    if not isinstance(device_id, str) or _DEVICE_ID.fullmatch(device_id) is None:
        raise LibraryError("设备注册失败")
    return device_id


def _save_device(path: str, device_id: str, name: str) -> None:
    parent = os.path.dirname(os.path.abspath(path))
    if parent:
        os.makedirs(parent, exist_ok=True)
    temporary = path + ".partial"
    with open(temporary, "w", encoding="utf-8") as handle:
        json.dump({"device_id": device_id, "name": name}, handle, ensure_ascii=False)
        handle.write("\n")
        handle.flush()
        os.fsync(handle.fileno())
    os.replace(temporary, path)


def _load_device(path: str) -> str:
    try:
        with open(path, encoding="utf-8") as handle:
            payload = json.load(handle)
    except (OSError, json.JSONDecodeError, UnicodeError) as exc:
        raise LibraryError("读不到设备") from exc
    if not isinstance(payload, dict):
        raise LibraryError("设备文件无效")
    device_id = payload.get("device_id")
    if not isinstance(device_id, str) or _DEVICE_ID.fullmatch(device_id) is None:
        raise LibraryError("设备文件无效")
    if not isinstance(payload.get("name"), str):
        raise LibraryError("设备文件无效")
    return device_id


def _client(state: str) -> LibraryClient:
    device_id = _load_device(os.path.join(state, "device.json"))
    return LibraryClient.from_endpoint(os.path.join(state, "endpoint.json"), device_id)


def _real_directory(path: str) -> bool:
    return not os.path.islink(path) and os.path.isdir(path)


def _relative_posix(text: str) -> str | None:
    if text == "" or "\x00" in text:
        return None
    # Windows 反斜杠也要收成和 Mac 相同的 POSIX 相对路径，节点 id 才一致。
    normalized = text.replace("\\", "/")
    if os.path.isabs(text) or os.path.isabs(normalized):
        return None
    path = PurePosixPath(normalized)
    if path.is_absolute():
        return None
    parts: list[str] = []
    for part in path.parts:
        if part == "..":
            return None
        if part in ("", "."):
            continue
        parts.append(part)
    if not parts:
        return None
    return "/".join(parts)


def _locate(root: str, rel: str) -> tuple[str, str] | None:
    posix = _relative_posix(rel)
    if posix is None:
        return None
    candidate = os.path.normpath(os.path.join(root, *posix.split("/")))
    base = os.path.normpath(root)
    try:
        inside = os.path.commonpath([base, candidate]) == base
    except ValueError:
        return None
    if not inside or candidate == base:
        return None
    return candidate, posix


def directory_node_id(posix: str, dataset_id: str | None = None) -> str:
    """同一数据集里的相对路径共用标识。不同数据集即使路径相同也不共用。

    不传数据集时保持原来的「dir:相对路径」标识，已有冷文件仍能按旧标识取回。
    """
    token = "dir:" + posix
    if dataset_id:
        token = "dataset:" + dataset_id + "/" + token
    return str(uuid.uuid5(uuid.NAMESPACE_URL, token))


def _node_id(posix: str) -> str:
    return directory_node_id(posix)


def _caused_by_offline(exc: BaseException) -> bool:
    current: BaseException | None = exc
    seen: set[int] = set()
    while current is not None and id(current) not in seen:
        seen.add(id(current))
        if isinstance(current, urllib.error.HTTPError):
            return False
        if isinstance(current, (urllib.error.URLError, TimeoutError, ConnectionError)):
            return True
        current = current.__cause__
    return False


if __name__ == "__main__":
    raise SystemExit(main())
