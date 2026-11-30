"""整文件哈希和分块计划。"""

from __future__ import annotations

import hashlib
import os
from dataclasses import dataclass

WHOLE_FILE_MAX = 8388608
CHUNK_SIZE = 4194304


@dataclass(frozen=True)
class BlockPlan:
    whole_sha256: str
    blocks: tuple[tuple[str, int], ...]


def sha256_file(path: str) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        while True:
            chunk = handle.read(1024 * 1024)
            if not chunk:
                break
            digest.update(chunk)
    return digest.hexdigest()


def plan_file(path: str) -> BlockPlan:
    size = os.path.getsize(path)
    with open(path, "rb") as handle:
        if size <= WHOLE_FILE_MAX:
            data = handle.read()
            digest = hashlib.sha256(data).hexdigest()
            return BlockPlan(digest, ((digest, len(data)),))
        whole = hashlib.sha256()
        blocks: list[tuple[str, int]] = []
        while True:
            data = handle.read(CHUNK_SIZE)
            if not data:
                break
            whole.update(data)
            blocks.append((hashlib.sha256(data).hexdigest(), len(data)))
    return BlockPlan(whole.hexdigest(), tuple(blocks))
