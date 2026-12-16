"""节点、内容和修订。只有服务进程写入。"""

from __future__ import annotations

import json
import os
import sqlite3
import threading
from dataclasses import dataclass
from datetime import datetime, timezone

from 资料库.blocks import LibraryError

INBOX_DEVICE_ID = "inbox"
_MODES = {"client", "inbox"}
_STATES = {"hot", "cold", "pinned", "uploading", "missing"}


@dataclass(frozen=True)
class CommitResult:
    rev: int
    conflict: bool
    content_id: str
    created: bool


@dataclass(frozen=True)
class Change:
    rev: int
    node_id: str
    op: str
    payload: dict


class Catalog:
    def __init__(self, path: str) -> None:
        parent = os.path.dirname(os.path.abspath(path))
        if parent:
            os.makedirs(parent, exist_ok=True)
        self.path = path
        self._lock = threading.Lock()
        self.conn = sqlite3.connect(path, timeout=5, check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA journal_mode=WAL")
        self.conn.execute("PRAGMA busy_timeout=5000")
        self.conn.execute("PRAGMA foreign_keys=ON")
        self._create()
        self.ensure_device(INBOX_DEVICE_ID, "收件目录")

    def close(self) -> None:
        conn = self.conn
        if conn is None:
            return
        self.conn = None
        conn.close()

    def _create(self) -> None:
        self.conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS devices (
                device_id TEXT PRIMARY KEY,
                name TEXT NOT NULL,
                created_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS contents (
                content_id TEXT PRIMARY KEY,
                size INTEGER NOT NULL
            );
            CREATE TABLE IF NOT EXISTS content_blocks (
                content_id TEXT NOT NULL,
                ordinal INTEGER NOT NULL,
                digest TEXT NOT NULL,
                size INTEGER NOT NULL,
                PRIMARY KEY (content_id, ordinal)
            );
            CREATE TABLE IF NOT EXISTS nodes (
                node_id TEXT PRIMARY KEY,
                parent_id TEXT NOT NULL,
                name TEXT NOT NULL,
                kind TEXT NOT NULL,
                size INTEGER NOT NULL,
                mtime_ns INTEGER NOT NULL,
                content_id TEXT NOT NULL,
                deleted INTEGER NOT NULL DEFAULT 0
            );
            CREATE TABLE IF NOT EXISTS node_contents (
                node_id TEXT NOT NULL,
                content_id TEXT NOT NULL,
                PRIMARY KEY (node_id, content_id)
            );
            CREATE TABLE IF NOT EXISTS revisions (
                rev INTEGER PRIMARY KEY,
                node_id TEXT NOT NULL,
                op TEXT NOT NULL,
                payload TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS placements (
                node_id TEXT NOT NULL,
                device_id TEXT NOT NULL,
                state TEXT NOT NULL,
                PRIMARY KEY (node_id, device_id)
            );
            CREATE TABLE IF NOT EXISTS inbox_seen (
                rel_path TEXT PRIMARY KEY,
                size INTEGER NOT NULL,
                mtime_ns INTEGER NOT NULL
            );
            CREATE TABLE IF NOT EXISTS excerpts (
                content_id TEXT PRIMARY KEY,
                body TEXT NOT NULL
            );
            """
        )
        self.conn.commit()

    def ensure_device(self, device_id: str, name: str) -> None:
        with self._lock:
            self.conn.execute("BEGIN IMMEDIATE")
            try:
                self.conn.execute(
                    "INSERT INTO devices(device_id, name, created_at) VALUES (?, ?, ?) "
                    "ON CONFLICT(device_id) DO NOTHING",
                    (device_id, name, _now()),
                )
                self.conn.commit()
            except Exception:
                self.conn.rollback()
                raise

    def changes_since(self, rev: int) -> list[Change]:
        with self._lock:
            rows = self.conn.execute(
                "SELECT rev, node_id, op, payload FROM revisions WHERE rev > ? ORDER BY rev",
                (rev,),
            ).fetchall()
        return [
            Change(row["rev"], row["node_id"], row["op"], json.loads(row["payload"]))
            for row in rows
        ]

    def node(self, node_id: str) -> dict | None:
        with self._lock:
            row = self.conn.execute(
                "SELECT * FROM nodes WHERE node_id = ?",
                (node_id,),
            ).fetchone()
        if row is None:
            return None
        return _node_dict(row)

    def content(self, content_id: str) -> dict | None:
        with self._lock:
            row = self.conn.execute(
                "SELECT content_id, size FROM contents WHERE content_id = ?",
                (content_id,),
            ).fetchone()
            if row is None:
                return None
            blocks = self.conn.execute(
                "SELECT digest, size FROM content_blocks WHERE content_id = ? ORDER BY ordinal",
                (content_id,),
            ).fetchall()
        return {
            "content_id": row["content_id"],
            "size": row["size"],
            "blocks": [{"digest": item["digest"], "size": item["size"]} for item in blocks],
        }

    def excerpt(self, content_id: str) -> list[dict] | None:
        with self._lock:
            row = self.conn.execute(
                "SELECT body FROM excerpts WHERE content_id = ?",
                (content_id,),
            ).fetchone()
        if row is None:
            return None
        found = json.loads(row["body"])
        if not isinstance(found, list):
            return None
        return found

    def inbox_seen(self, rel_path: str) -> tuple[int, int] | None:
        with self._lock:
            row = self.conn.execute(
                "SELECT size, mtime_ns FROM inbox_seen WHERE rel_path = ?",
                (rel_path,),
            ).fetchone()
        if row is None:
            return None
        return int(row["size"]), int(row["mtime_ns"])

    def mark_inbox(self, rel_path: str, size: int, mtime_ns: int) -> None:
        with self._lock:
            self.conn.execute("BEGIN IMMEDIATE")
            try:
                self.conn.execute(
                    "INSERT INTO inbox_seen(rel_path, size, mtime_ns) VALUES (?, ?, ?) "
                    "ON CONFLICT(rel_path) DO UPDATE SET size = excluded.size, mtime_ns = excluded.mtime_ns",
                    (rel_path, size, mtime_ns),
                )
                self.conn.commit()
            except Exception:
                self.conn.rollback()
                raise

    def commit_file(
        self,
        *,
        device_id: str,
        node_id: str,
        parent_id: str,
        name: str,
        size: int,
        mtime_ns: int,
        whole_sha256: str,
        blocks: tuple[tuple[str, int], ...],
        mode: str,
        excerpt: list | None = None,
    ) -> CommitResult:
        if mode not in _MODES:
            raise LibraryError("未知的提交方式")
        with self._lock:
            self.conn.execute("BEGIN IMMEDIATE")
            try:
                self._require_device(device_id)
                self._store_content(whole_sha256, size, blocks)
                excerpt_changed = False
                if excerpt is not None:
                    normalized = _normalize_excerpt(excerpt)
                    if normalized:
                        excerpt_changed = self._write_excerpt(whole_sha256, normalized)
                self.conn.execute(
                    "INSERT OR IGNORE INTO node_contents(node_id, content_id) VALUES (?, ?)",
                    (node_id, whole_sha256),
                )
                current = self.conn.execute(
                    "SELECT * FROM nodes WHERE node_id = ?",
                    (node_id,),
                ).fetchone()
                if current is None:
                    self.conn.execute(
                        "INSERT INTO nodes(node_id, parent_id, name, kind, size, mtime_ns, content_id, deleted) "
                        "VALUES (?, ?, ?, 'file', ?, ?, ?, 0)",
                        (node_id, parent_id, name, size, mtime_ns, whole_sha256),
                    )
                    rev = self._add_revision(
                        node_id,
                        "upsert",
                        _file_payload(parent_id, name, size, mtime_ns, whole_sha256),
                    )
                    self.conn.commit()
                    return CommitResult(rev, False, whole_sha256, True)
                incumbent = current["content_id"]
                if incumbent == whole_sha256:
                    if excerpt_changed:
                        rev = self._add_revision(
                            node_id, "excerpt", {"content_id": whole_sha256})
                    else:
                        rev = self._latest_rev(node_id)
                    self.conn.commit()
                    return CommitResult(rev, False, incumbent, False)
                if mode == "client":
                    rev = self._add_revision(
                        node_id,
                        "conflict",
                        {"incumbent": incumbent, "incoming": whole_sha256},
                    )
                    self.conn.commit()
                    return CommitResult(rev, True, incumbent, True)
                self.conn.execute(
                    "UPDATE nodes SET parent_id = ?, name = ?, size = ?, mtime_ns = ?, content_id = ? "
                    "WHERE node_id = ?",
                    (parent_id, name, size, mtime_ns, whole_sha256, node_id),
                )
                rev = self._add_revision(
                    node_id,
                    "upsert",
                    _file_payload(parent_id, name, size, mtime_ns, whole_sha256),
                )
                self.conn.commit()
                return CommitResult(rev, False, whole_sha256, True)
            except Exception:
                self.conn.rollback()
                raise

    def commit_meta(
        self,
        *,
        node_id: str,
        name: str | None = None,
        parent_id: str | None = None,
    ) -> CommitResult:
        with self._lock:
            self.conn.execute("BEGIN IMMEDIATE")
            try:
                current = self.conn.execute(
                    "SELECT * FROM nodes WHERE node_id = ?",
                    (node_id,),
                ).fetchone()
                if current is None:
                    raise LibraryError("节点不存在")
                new_name = current["name"] if name is None else name
                new_parent = current["parent_id"] if parent_id is None else parent_id
                self.conn.execute(
                    "UPDATE nodes SET name = ?, parent_id = ? WHERE node_id = ?",
                    (new_name, new_parent, node_id),
                )
                rev = self._add_revision(
                    node_id,
                    "upsert",
                    _file_payload(
                        new_parent,
                        new_name,
                        int(current["size"]),
                        int(current["mtime_ns"]),
                        current["content_id"],
                    ),
                )
                self.conn.commit()
                return CommitResult(rev, False, current["content_id"], True)
            except Exception:
                self.conn.rollback()
                raise

    def choose(self, *, node_id: str, content_id: str) -> CommitResult:
        with self._lock:
            self.conn.execute("BEGIN IMMEDIATE")
            try:
                current = self.conn.execute(
                    "SELECT * FROM nodes WHERE node_id = ?",
                    (node_id,),
                ).fetchone()
                if current is None:
                    raise LibraryError("节点不存在")
                known = self.conn.execute(
                    "SELECT 1 FROM node_contents WHERE node_id = ? AND content_id = ?",
                    (node_id, content_id),
                ).fetchone()
                if known is None:
                    raise LibraryError("这个节点没有这份内容")
                self.conn.execute(
                    "UPDATE nodes SET content_id = ? WHERE node_id = ?",
                    (content_id, node_id),
                )
                rev = self._add_revision(node_id, "choose", {"content_id": content_id})
                self.conn.commit()
                return CommitResult(rev, False, content_id, True)
            except Exception:
                self.conn.rollback()
                raise

    def set_placement(self, *, device_id: str, node_id: str, state: str) -> CommitResult:
        if state not in _STATES:
            raise LibraryError("未知的放置状态")
        with self._lock:
            self.conn.execute("BEGIN IMMEDIATE")
            try:
                self._require_device(device_id)
                current = self.conn.execute(
                    "SELECT 1 FROM nodes WHERE node_id = ?",
                    (node_id,),
                ).fetchone()
                if current is None:
                    raise LibraryError("节点不存在")
                self.conn.execute(
                    "INSERT INTO placements(node_id, device_id, state) VALUES (?, ?, ?) "
                    "ON CONFLICT(node_id, device_id) DO UPDATE SET state = excluded.state",
                    (node_id, device_id, state),
                )
                rev = self._add_revision(
                    node_id,
                    "placement",
                    {"device_id": device_id, "state": state},
                )
                self.conn.commit()
                content = self.conn.execute(
                    "SELECT content_id FROM nodes WHERE node_id = ?",
                    (node_id,),
                ).fetchone()
                return CommitResult(rev, False, content["content_id"], True)
            except Exception:
                self.conn.rollback()
                raise

    def _require_device(self, device_id: str) -> None:
        row = self.conn.execute(
            "SELECT 1 FROM devices WHERE device_id = ?",
            (device_id,),
        ).fetchone()
        if row is None:
            raise LibraryError("设备未注册")

    def _write_excerpt(self, content_id: str, chunks: list[dict]) -> bool:
        """调用方已持有写事务。正文变了才返回真。"""
        encoded = json.dumps(chunks, ensure_ascii=False, separators=(",", ":"))
        row = self.conn.execute(
            "SELECT body FROM excerpts WHERE content_id = ?",
            (content_id,),
        ).fetchone()
        if row is not None and row["body"] == encoded:
            return False
        self.conn.execute(
            "INSERT INTO excerpts(content_id, body) VALUES (?, ?) "
            "ON CONFLICT(content_id) DO UPDATE SET body = excluded.body",
            (content_id, encoded),
        )
        return True

    def _store_content(self, content_id: str, size: int, blocks: tuple[tuple[str, int], ...]) -> None:
        self.conn.execute(
            "INSERT OR IGNORE INTO contents(content_id, size) VALUES (?, ?)",
            (content_id, size),
        )
        for ordinal, (digest, block_size) in enumerate(blocks):
            self.conn.execute(
                "INSERT OR IGNORE INTO content_blocks(content_id, ordinal, digest, size) "
                "VALUES (?, ?, ?, ?)",
                (content_id, ordinal, digest, block_size),
            )

    def _add_revision(self, node_id: str, op: str, payload: dict) -> int:
        rev = self.conn.execute("SELECT COALESCE(MAX(rev), 0) + 1 FROM revisions").fetchone()[0]
        self.conn.execute(
            "INSERT INTO revisions(rev, node_id, op, payload) VALUES (?, ?, ?, ?)",
            (rev, node_id, op, json.dumps(payload, ensure_ascii=False, separators=(",", ":"))),
        )
        return int(rev)

    def _latest_rev(self, node_id: str) -> int:
        row = self.conn.execute(
            "SELECT rev FROM revisions WHERE node_id = ? ORDER BY rev DESC LIMIT 1",
            (node_id,),
        ).fetchone()
        return int(row["rev"]) if row is not None else 0


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


_EXCERPT_MAX_CHUNKS = 100
_EXCERPT_MAX_CHARS = 80000


def _normalize_excerpt(excerpt: list) -> list[dict]:
    if not isinstance(excerpt, list) or len(excerpt) > _EXCERPT_MAX_CHUNKS:
        raise LibraryError("摘录无效")
    chunks: list[dict] = []
    total = 0
    for item in excerpt:
        if not isinstance(item, dict):
            raise LibraryError("摘录无效")
        position = item.get("position")
        location = item.get("location")
        text = item.get("text")
        if isinstance(position, bool) or not isinstance(position, int) or position < 0:
            raise LibraryError("摘录无效")
        if not isinstance(location, str) or len(location) > 80 or not isinstance(text, str):
            raise LibraryError("摘录无效")
        total += len(text)
        if total > _EXCERPT_MAX_CHARS:
            raise LibraryError("摘录无效")
        chunks.append({"position": position, "location": location, "text": text})
    return chunks


def _file_payload(parent_id: str, name: str, size: int, mtime_ns: int, content_id: str) -> dict:
    return {
        "name": name,
        "parent_id": parent_id,
        "content_id": content_id,
        "size": size,
        "mtime_ns": mtime_ns,
        "kind": "file",
    }


def _node_dict(row: sqlite3.Row) -> dict:
    return {
        "node_id": row["node_id"],
        "parent_id": row["parent_id"],
        "name": row["name"],
        "kind": row["kind"],
        "content_id": row["content_id"],
        "deleted": bool(row["deleted"]),
    }
