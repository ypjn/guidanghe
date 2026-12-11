"""手动上传前的清单。生成清单和真正读文件发送时各核对一次。"""

from __future__ import annotations

import hashlib
import os
from dataclasses import dataclass, field

from library_agent import upload_local
from scanner import _is_junction
from scheme_store import app_data_dir
from 资料库.hashing import sha256_file


@dataclass
class UploadItem:
    path: str
    rel: str
    size: int
    sha256: str
    included: bool
    reason: str = ""


@dataclass
class UploadManifest:
    root: str
    space_id: str
    dataset_id: str
    destination: str
    items: list[UploadItem] = field(default_factory=list)

    @property
    def included(self) -> list[UploadItem]:
        return [item for item in self.items if item.included]

    @property
    def excluded(self) -> list[UploadItem]:
        return [item for item in self.items if not item.included]

    @property
    def total_bytes(self) -> int:
        return sum(item.size for item in self.included)

    @property
    def token(self) -> str:
        lines = [
            f"{item.rel}\t{item.sha256}\t{item.size}"
            for item in self.included
        ]
        return hashlib.sha256("\n".join(lines).encode("utf-8")).hexdigest()


@dataclass
class SendResult:
    stale: bool
    sent: list[str] = field(default_factory=list)
    failed: list[str] = field(default_factory=list)


def build_upload_manifest(
    root: str,
    space_id: str,
    paths: list[str],
    *,
    dataset_id: str,
    destination: str,
    protected: list[str] | None = None,
) -> UploadManifest:
    manifest = UploadManifest(
        root=os.path.abspath(root),
        space_id=space_id,
        dataset_id=dataset_id,
        destination=destination,
    )
    seen: set[str] = set()
    for raw in paths:
        path = os.path.abspath(raw)
        if path in seen:
            continue
        seen.add(path)
        reason = _exclude_reason(root, path, protected or [])
        if reason:
            manifest.items.append(UploadItem(path, _display_rel(root, path), 0, "", False, reason))
            continue
        try:
            digest = sha256_file(path)
            size = os.path.getsize(path)
        except OSError:
            manifest.items.append(UploadItem(
                path, _display_rel(root, path), 0, "", False, "现在读不到这个文件"))
            continue
        manifest.items.append(UploadItem(
            path, _display_rel(root, path), size, digest, True, ""))
    return manifest


def send_confirmed_manifest(
    manifest: UploadManifest,
    *,
    store,
    client,
    protected: list[str] | None = None,
    organize_busy: bool = False,
    cancel: list | None = None,
    on_progress=None,
) -> SendResult:
    """按确认时的摘要再读一遍。范围或内容变了就整批不发。"""
    fresh = build_upload_manifest(
        manifest.root,
        manifest.space_id,
        [item.path for item in manifest.items],
        dataset_id=manifest.dataset_id,
        destination=manifest.destination,
        protected=protected,
    )
    if fresh.token != manifest.token or len(fresh.included) != len(manifest.included):
        return SendResult(stale=True)
    confirmed = {item.rel: item.sha256 for item in manifest.included}
    sent: list[str] = []
    failed: list[str] = []
    total = len(fresh.included)
    for index, item in enumerate(fresh.included, start=1):
        if cancel and cancel[0]:
            break
        if on_progress is not None:
            on_progress(index, total, item.rel)
        if confirmed.get(item.rel) != item.sha256:
            return SendResult(stale=True, sent=sent, failed=failed)
        ok = upload_local(
            item.path,
            root=manifest.root,
            space_id=manifest.space_id,
            store=store,
            client=client,
            organize_busy=organize_busy,
            dataset_id=manifest.dataset_id,
            expected_sha256=confirmed.get(item.rel),
            protected_paths=list(protected) if protected else None,
        )
        if ok and os.path.exists(item.path):
            sent.append(item.path)
            continue
        try:
            current = sha256_file(item.path)
        except OSError:
            current = None
        if current != confirmed.get(item.rel):
            return SendResult(stale=True, sent=sent, failed=failed)
        failed.append(item.path)
    return SendResult(stale=False, sent=sent, failed=failed)


def _display_rel(root: str, path: str) -> str:
    try:
        rel = os.path.relpath(path, root)
    except ValueError:
        return os.path.basename(path)
    return rel.replace("\\", "/")


def _exclude_reason(root: str, path: str, protected: list[str]) -> str:
    if os.path.islink(path) or _is_junction(path):
        return "链接或联接点不上传"
    if not os.path.isfile(path):
        return "不是普通文件"
    rel = _display_rel(root, path)
    parts = rel.split("/")
    if rel.startswith("../") or rel == ".." or any(part in {"", ".", ".."} for part in parts):
        return "在所选文件夹外面"
    if ".organizer" in parts:
        return "整理记录不上传"
    try:
        real_root = os.path.realpath(root)
        real_file = os.path.realpath(path)
        if os.path.commonpath([real_root, real_file]) != real_root:
            return "在所选文件夹外面"
        app_root = os.path.realpath(app_data_dir())
        if os.path.commonpath([app_root, real_file]) == app_root:
            return "应用数据不上传"
    except (OSError, ValueError):
        return "路径现在不能确认"
    for item in protected:
        try:
            guard = item if os.path.isabs(item) else os.path.join(root, item)
            real_guard = os.path.realpath(guard)
            if os.path.commonpath([real_guard, real_file]) == real_guard:
                return "在保护目录里"
        except (OSError, ValueError):
            continue
    return ""
