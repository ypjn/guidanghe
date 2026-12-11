"""资料库客户端。校验没完成时，不删除本地文件。"""

from __future__ import annotations

import errno
import hashlib
import json
import os
import urllib.error
import uuid
import urllib.parse
import urllib.request
from collections.abc import Callable

from 资料库.blocks import LibraryError
from 资料库.catalog import Change, CommitResult
from 资料库.hashing import plan_file, sha256_file
from 资料库.safety import VerifyReport, may_release_local


def parse_base_url(url: str) -> tuple[str, int]:
    parsed = urllib.parse.urlsplit(url)
    if parsed.scheme != "http" or not parsed.hostname or parsed.port is None:
        raise LibraryError("基址必须是带端口的 http 地址")
    if parsed.path not in ("", "/") or parsed.query or parsed.fragment:
        raise LibraryError("基址不能带路径")
    return parsed.hostname, parsed.port


class LibraryClient:
    def __init__(self, base_url: str, device_id: str) -> None:
        host, port = parse_base_url(base_url)
        self.base = f"http://{host}:{port}"
        self.device_id = device_id

    @classmethod
    def from_endpoint(cls, path: str, device_id: str) -> LibraryClient:
        from 资料库.endpoint import load_endpoint

        return cls(load_endpoint(path), device_id)

    def probe(self) -> bool:
        try:
            status, raw = self._open("GET", "/health", timeout=15)
        except LibraryError:
            return False
        if status != 200:
            return False
        try:
            body = json.loads(raw.decode("utf-8"))
        except (UnicodeError, json.JSONDecodeError):
            return False
        return body.get("ok") is True

    def upload_file(
        self,
        path: str,
        *,
        node_id: str,
        parent_id: str = "",
        name: str | None = None,
        excerpt: list | None = None,
        expected_sha256: str | None = None,
    ) -> CommitResult:
        planned = plan_file(path)
        if expected_sha256 is not None and planned.whole_sha256 != expected_sha256:
            raise LibraryError("读取期间文件变了，未上传")
        chunks = _read_blocks(path, planned.blocks)
        listing = self._json("POST", "/blocks/query", {"digests": [digest for digest, _size in planned.blocks]})
        missing = set(listing["missing"])
        for digest, data in zip((item[0] for item in planned.blocks), chunks):
            if digest not in missing:
                continue
            self._open(
                "PUT",
                "/blocks/" + digest,
                data,
                {"Content-Type": "application/octet-stream"},
            )
        stat = os.stat(path)
        body = {
            "device_id": self.device_id,
            "node_id": node_id,
            "parent_id": parent_id,
            "name": name or os.path.basename(path),
            "size": stat.st_size,
            "mtime_ns": stat.st_mtime_ns,
            "whole_sha256": planned.whole_sha256,
            "blocks": [{"digest": digest, "size": size} for digest, size in planned.blocks],
        }
        if excerpt:
            body["excerpt"] = excerpt
        result = self._json("POST", "/nodes", body)
        return CommitResult(
            int(result["rev"]),
            bool(result["conflict"]),
            str(result["content_id"]),
            bool(result["created"]),
        )

    def fetch_excerpt(self, content_id: str) -> list[dict]:
        """没有摘录时返回空列表。网络错误仍然抛出。"""
        try:
            body = self._json(
                "GET", "/contents/" + urllib.parse.quote(content_id, safe="") + "/excerpt")
        except LibraryError as exc:
            if " -> 404 " in str(exc):
                return []
            raise
        chunks = body.get("chunks")
        if not isinstance(chunks, list):
            return []
        return [item for item in chunks if isinstance(item, dict)]

    def choose(self, node_id: str, content_id: str) -> CommitResult:
        """冲突时选定一份内容。另一份仍留在库里，直到这次选择写入。"""
        result = self._json(
            "POST",
            "/nodes/" + urllib.parse.quote(node_id, safe="") + "/choose",
            {"content_id": content_id},
        )
        return CommitResult(
            int(result["rev"]),
            bool(result["conflict"]),
            str(result["content_id"]),
            bool(result["created"]),
        )

    def download_content(self, content_id: str, dest: str) -> None:
        found = self._json("GET", "/contents/" + urllib.parse.quote(content_id, safe=""))
        if os.path.lexists(dest):
            if os.path.isfile(dest) and not os.path.islink(dest) and sha256_file(dest) == content_id:
                return
            raise LibraryError("目标已有不同内容，未覆盖")
        parent = os.path.dirname(os.path.abspath(dest)) or "."
        os.makedirs(parent, exist_ok=True)
        owned: tuple[int, str] | None = None
        try:
            owned = _exclusive_partial(parent)
            fd, staging = owned
            with os.fdopen(fd, "wb") as handle:
                for block in found["blocks"]:
                    _status, data = self._open("GET", "/blocks/" + block["digest"])
                    if len(data) != int(block["size"]) or hashlib.sha256(data).hexdigest() != block["digest"]:
                        raise LibraryError("取回的块和清单不一致")
                    handle.write(data)
                handle.flush()
                os.fsync(handle.fileno())
            if sha256_file(staging) != content_id:
                raise LibraryError("取回的正文和内容摘要不一致")
            if os.path.lexists(dest):
                if not (os.path.isfile(dest) and not os.path.islink(dest) and sha256_file(dest) == content_id):
                    raise LibraryError("目标已有不同内容，未覆盖")
                return
            _publish_download(staging, dest)
        finally:
            if owned is not None:
                staging = owned[1]
                if os.path.lexists(staging) and os.path.abspath(staging) != os.path.abspath(dest):
                    try:
                        os.remove(staging)
                    except OSError:
                        pass

    def pull(self, since: int, wait: int = 0) -> list[Change]:
        body = self._json("GET", f"/changes?since={since}&wait={wait}")
        return [
            Change(int(item["rev"]), str(item["node_id"]), str(item["op"]), dict(item["payload"]))
            for item in body["revisions"]
        ]

    def archive_local(
        self,
        path: str,
        *,
        node_id: str,
        index_marked_cold: bool,
        before_delete: Callable[[], None] | None = None,
    ) -> bool:
        try:
            return self._archive_local(path, node_id, index_marked_cold, before_delete)
        except (LibraryError, OSError):
            return False

    def _archive_local(
        self,
        path: str,
        node_id: str,
        index_marked_cold: bool,
        before_delete: Callable[[], None] | None,
    ) -> bool:
        if not self.probe():
            return False
        if os.path.islink(path) or not os.path.isfile(path):
            return False
        node = self._json("GET", "/nodes/" + urllib.parse.quote(node_id, safe=""))
        content_id = str(node["content_id"])
        if sha256_file(path) != content_id:
            return False
        content = self._json("GET", "/contents/" + urllib.parse.quote(content_id, safe=""))
        if content.get("content_id") != content_id:
            return False
        if not index_marked_cold:
            return False
        self._json(
            "POST",
            "/placements",
            {"device_id": self.device_id, "node_id": node_id, "state": "cold"},
        )
        if before_delete is not None:
            before_delete()
        report = VerifyReport(
            True,
            True,
            True,
            sha256_file(path) == content_id,
        )
        if not may_release_local(report):
            return False
        os.remove(path)
        return True

    def _json(self, method: str, path: str, payload: dict | None = None) -> dict:
        body = None if payload is None else json.dumps(payload).encode("utf-8")
        headers = {"Content-Type": "application/json; charset=utf-8"} if body is not None else None
        _status, raw = self._open(method, path, body, headers)
        if not raw:
            return {}
        return json.loads(raw.decode("utf-8"))

    def _open(
        self,
        method: str,
        path: str,
        body: bytes | None = None,
        headers: dict | None = None,
        timeout: float = 60,
    ) -> tuple[int, bytes]:
        request = urllib.request.Request(self.base + path, data=body, headers=headers or {}, method=method)
        try:
            with urllib.request.urlopen(request, timeout=timeout) as response:
                return response.status, response.read()
        except urllib.error.HTTPError as exc:
            try:
                detail = exc.read()
            finally:
                exc.close()
            raise LibraryError(f"{method} {path} -> {exc.code} {detail[:200]!r}") from exc
        except urllib.error.URLError as exc:
            raise LibraryError(str(exc.reason)) from exc
        except OSError as exc:
            raise LibraryError(str(exc)) from exc


def _exclusive_partial(directory: str) -> tuple[int, str]:
    flags = os.O_CREAT | os.O_EXCL | os.O_WRONLY
    for _ in range(8):
        path = os.path.join(directory, f".archivebox-{uuid.uuid4().hex}.partial")
        try:
            return os.open(path, flags, 0o600), path
        except FileExistsError:
            continue
        except OSError as exc:
            if exc.errno == errno.EEXIST:
                continue
            raise
    raise LibraryError("不能在目标文件夹建立独占的临时文件")


def _publish_download(staging: str, dest: str) -> None:
    if os.path.lexists(dest):
        raise LibraryError("目标已有不同内容，未覆盖")
    if os.name == "nt":
        os.rename(staging, dest)
        return
    try:
        os.link(staging, dest)
    except OSError as exc:
        if exc.errno == errno.EEXIST:
            raise LibraryError("目标已有不同内容，未覆盖") from exc
        if exc.errno in {
            errno.EPERM, errno.ENOTSUP, errno.EOPNOTSUPP, getattr(errno, "ENOTSUP", 45),
        }:
            raise LibraryError("这个卷不能在不覆盖的前提下提交文件，请另选目的地") from exc
        raise


def _read_blocks(path: str, blocks: tuple[tuple[str, int], ...]) -> list[bytes]:
    chunks: list[bytes] = []
    with open(path, "rb") as handle:
        for digest, size in blocks:
            data = handle.read(size)
            if len(data) != size or hashlib.sha256(data).hexdigest() != digest:
                raise LibraryError("读取期间文件变了，未上传")
            chunks.append(data)
        if handle.read(1):
            raise LibraryError("读取期间文件变了，未上传")
    return chunks
