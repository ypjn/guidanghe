"""内容寻址的块。校验通过并 fsync 之后才发布。"""

from __future__ import annotations

import errno
import hashlib
import os
import re
import uuid
from collections.abc import Callable

_DIGEST = re.compile(r"^[0-9a-f]{64}$")


class LibraryError(Exception):
    pass


class DiskFull(LibraryError):
    pass


def published_path(root: str, digest: str) -> str:
    if not _DIGEST.fullmatch(digest or ""):
        raise LibraryError("块摘要必须是 64 位小写十六进制")
    return os.path.join(root, "blocks", digest[:2], digest[2:4], digest)


class BlockStore:
    def __init__(
        self,
        root: str,
        *,
        before_publish: Callable[[], None] | None = None,
        write_all: Callable[[str, bytes], None] | None = None,
    ) -> None:
        self.root = root
        self.before_publish = before_publish
        self.write_all = write_all

    def has(self, digest: str) -> bool:
        return os.path.isfile(published_path(self.root, digest))

    def get(self, digest: str) -> bytes:
        path = published_path(self.root, digest)
        with open(path, "rb") as handle:
            data = handle.read()
        if hashlib.sha256(data).hexdigest() != digest:
            raise LibraryError("已发布的块和摘要不一致")
        return data

    def put(self, digest: str, data: bytes) -> str:
        if not _DIGEST.fullmatch(digest or ""):
            raise LibraryError("块摘要必须是 64 位小写十六进制")
        if hashlib.sha256(data).hexdigest() != digest:
            raise LibraryError("正文和摘要不一致")
        final = published_path(self.root, digest)
        if os.path.exists(final):
            with open(final, "rb") as handle:
                existing = handle.read()
            if hashlib.sha256(existing).hexdigest() == digest:
                return "exists"
            raise LibraryError("已发布的块已损坏，未覆盖")
        tmp_dir = os.path.join(self.root, "tmp")
        os.makedirs(tmp_dir, exist_ok=True)
        tmp_name = os.path.join(tmp_dir, f"{digest}.{uuid.uuid4().hex}.partial")
        published = False
        try:
            self._write(tmp_name, data)
            if self.before_publish is not None:
                try:
                    self.before_publish()
                except LibraryError:
                    raise
                except Exception as exc:
                    raise LibraryError("发布前中断，块未留下") from exc
            os.makedirs(os.path.dirname(final), exist_ok=True)
            os.replace(tmp_name, final)
            published = True
            return "created"
        finally:
            if not published and os.path.exists(tmp_name):
                try:
                    os.remove(tmp_name)
                except OSError:
                    pass

    def _write(self, path: str, data: bytes) -> None:
        try:
            if self.write_all is not None:
                self.write_all(path, data)
                return
            with open(path, "wb") as handle:
                handle.write(data)
                handle.flush()
                os.fsync(handle.fileno())
        except OSError as exc:
            if exc.errno == errno.ENOSPC:
                raise DiskFull("磁盘已满，块未发布") from exc
            raise LibraryError("块写入失败") from exc
