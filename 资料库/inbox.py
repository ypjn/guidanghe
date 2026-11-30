"""启动时把收件目录里已经写完的文件补进修订。"""

from __future__ import annotations

import os
import uuid
from collections.abc import Callable

from 资料库.blocks import BlockStore
from 资料库.catalog import INBOX_DEVICE_ID, Catalog, CommitResult
from 资料库.hashing import plan_file

_SKIP_DIRS = {"blocks", "tmp"}


def ingest_inbox(
    catalog: Catalog,
    store: BlockStore,
    inbox: str,
    *,
    after_stat: Callable[[str], None] | None = None,
) -> list[CommitResult]:
    if not os.path.isdir(inbox):
        return []
    results: list[CommitResult] = []
    for dirpath, dirnames, filenames in os.walk(inbox):
        dirnames[:] = [name for name in dirnames if name not in _SKIP_DIRS]
        for filename in filenames:
            path = os.path.join(dirpath, filename)
            if os.path.islink(path) or not os.path.isfile(path):
                continue
            before = os.stat(path)
            if after_stat is not None:
                after_stat(path)
            after = os.stat(path)
            if before.st_size != after.st_size or before.st_mtime_ns != after.st_mtime_ns:
                continue
            rel = os.path.relpath(path, inbox).replace(os.sep, "/")
            seen = catalog.inbox_seen(rel)
            if seen == (after.st_size, after.st_mtime_ns):
                continue
            planned = plan_file(path)
            if sum(size for _, size in planned.blocks) != after.st_size:
                continue
            _publish(store, path, planned.blocks)
            node_id = str(uuid.uuid5(uuid.NAMESPACE_URL, "inbox:" + rel))
            result = catalog.commit_file(
                device_id=INBOX_DEVICE_ID,
                node_id=node_id,
                parent_id="",
                name=os.path.basename(path),
                size=after.st_size,
                mtime_ns=after.st_mtime_ns,
                whole_sha256=planned.whole_sha256,
                blocks=planned.blocks,
                mode="inbox",
            )
            catalog.mark_inbox(rel, after.st_size, after.st_mtime_ns)
            if result.created:
                results.append(result)
    return results


def _publish(store: BlockStore, path: str, blocks: tuple[tuple[str, int], ...]) -> None:
    with open(path, "rb") as handle:
        for digest, size in blocks:
            data = handle.read(size)
            store.put(digest, data)
