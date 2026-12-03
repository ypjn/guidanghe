"""归档候选和确认次数。数字按手册钉死，不从界面改。"""

from __future__ import annotations

import os
import sqlite3
import urllib.parse
from dataclasses import dataclass
from datetime import datetime, timedelta

from library_state import heat_db_path, opens_for
from 资料库.blocks import LibraryError
from 资料库.hashing import sha256_file

MIN_BYTES = 8388608
IDLE_DAYS = 30
FREE_BYTES = 21474836480
CONFIRM_LIMIT = 30


@dataclass(frozen=True)
class HeatFile:
    path: str
    size: int
    node_id: str


def is_candidate(
    item: HeatFile,
    *,
    now: datetime,
    opened_at: datetime | None,
    pinned: bool,
    organize_busy: bool,
    allowed: bool,
    server_verified: bool,
) -> bool:
    if item.size <= MIN_BYTES:
        return False
    if pinned or organize_busy or not allowed or not server_verified:
        return False
    if opened_at is None:
        return True
    return now - opened_at > timedelta(days=IDLE_DAYS)


def order_candidates(items: list[HeatFile], free_bytes: int) -> list[HeatFile]:
    if free_bytes < FREE_BYTES:
        return sorted(items, key=lambda item: item.size, reverse=True)
    return list(items)


def server_content_verified(client, path: str, node_id: str) -> bool:
    if not client.probe():
        return False
    try:
        node = client._json("GET", "/nodes/" + urllib.parse.quote(node_id, safe=""))
        return node.get("content_id") == sha256_file(path)
    except (LibraryError, OSError, AttributeError):
        return False


def latest_open(node_id: str) -> datetime | None:
    opened = opens_for(node_id)
    if not opened:
        return None
    try:
        return datetime.fromisoformat(opened[-1])
    except ValueError:
        return None


@dataclass(frozen=True)
class SpaceHeat:
    space_id: str
    confirmations: int
    auto_archive: bool


def _policy_conn() -> sqlite3.Connection:
    path = heat_db_path()
    parent = os.path.dirname(path)
    if parent:
        os.makedirs(parent, exist_ok=True)
    conn = sqlite3.connect(path)
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS space_heat (
            space_id TEXT PRIMARY KEY,
            confirmations INTEGER NOT NULL,
            auto_archive INTEGER NOT NULL
        )
        """
    )
    return conn


def space_heat(space_id: str) -> SpaceHeat:
    if not os.path.isfile(heat_db_path()):
        return SpaceHeat(space_id, 0, False)
    conn = _policy_conn()
    try:
        row = conn.execute(
            "SELECT confirmations, auto_archive FROM space_heat WHERE space_id = ?",
            (space_id,),
        ).fetchone()
    finally:
        conn.close()
    if row is None:
        return SpaceHeat(space_id, 0, False)
    return SpaceHeat(space_id, int(row[0]), bool(row[1]))


def set_auto_archive(space_id: str, enabled: bool) -> SpaceHeat:
    current = space_heat(space_id)
    if enabled and current.confirmations < CONFIRM_LIMIT:
        return current
    conn = _policy_conn()
    try:
        conn.execute(
            """
            INSERT INTO space_heat(space_id, confirmations, auto_archive)
            VALUES (?, ?, ?)
            ON CONFLICT(space_id) DO UPDATE SET auto_archive = excluded.auto_archive
            """,
            (space_id, current.confirmations, 1 if enabled else 0),
        )
        conn.commit()
    finally:
        conn.close()
    return space_heat(space_id)


def needs_confirmation(policy: SpaceHeat) -> bool:
    return policy.confirmations < CONFIRM_LIMIT or not policy.auto_archive


def show_auto_switch(policy: SpaceHeat) -> bool:
    return policy.confirmations >= CONFIRM_LIMIT


def record_confirmed_archive(space_id: str) -> SpaceHeat:
    current = space_heat(space_id)
    nxt = current.confirmations + 1
    conn = _policy_conn()
    try:
        conn.execute(
            """
            INSERT INTO space_heat(space_id, confirmations, auto_archive)
            VALUES (?, ?, ?)
            ON CONFLICT(space_id) DO UPDATE SET confirmations = excluded.confirmations
            """,
            (space_id, nxt, 1 if current.auto_archive else 0),
        )
        conn.commit()
    finally:
        conn.close()
    return space_heat(space_id)


def archive_confirm_lines(paths: list[str]) -> str:
    listed = "\n".join(paths)
    if listed:
        listed += "\n"
    return listed + "确认后本地正文才会离开这台电脑"


def archive_candidates(
    paths: list[str],
    *,
    root: str,
    space_id: str,
    now: datetime,
    client,
    organize_busy: bool,
    free_bytes: int,
    protected: bool = False,
    protected_prefixes: list[str] | None = None,
) -> list[str]:
    del space_id
    from library_agent import _posix_rel, _protect_prefixes_for_archive
    from library_state import is_pinned
    from 资料库.directory import directory_node_id
    from 资料库.policy import archive_allowed

    prefixes = _protect_prefixes_for_archive(root, protected_prefixes)
    if prefixes is None:
        return []
    chosen: list[HeatFile] = []
    for path in paths:
        posix = _posix_rel(root, path)
        if posix is None or not os.path.isfile(path):
            continue
        try:
            size = os.path.getsize(path)
        except OSError:
            continue
        node_id = directory_node_id(posix)
        item = HeatFile(path, size, node_id)
        if not is_candidate(
            item,
            now=now,
            opened_at=latest_open(node_id),
            pinned=is_pinned(node_id),
            organize_busy=organize_busy,
            allowed=archive_allowed(
                path, root, protected=protected, organize_busy=organize_busy,
                protected_prefixes=prefixes),
            server_verified=server_content_verified(client, path, node_id),
        ):
            continue
        chosen.append(item)
    return [item.path for item in order_candidates(chosen, free_bytes)]


def archive_with_confirmation(
    paths: list[str],
    *,
    root: str,
    space_id: str,
    store,
    client,
    now: datetime,
    ask,
    organize_busy: bool = False,
    free_bytes: int,
    protected: bool = False,
    protected_prefixes: list[str] | None = None,
) -> list[str]:
    from library_agent import archive_file

    done: list[str] = []
    for path in archive_candidates(
        paths, root=root, space_id=space_id, now=now, client=client,
        organize_busy=organize_busy, free_bytes=free_bytes, protected=protected,
        protected_prefixes=protected_prefixes,
    ):
        if needs_confirmation(space_heat(space_id)):
            if not ask([path]):
                continue
        if not archive_file(
            path, root=root, space_id=space_id, store=store, client=client,
            protected=protected, organize_busy=organize_busy,
            protected_prefixes=protected_prefixes,
        ):
            continue
        record_confirmed_archive(space_id)
        done.append(path)
    return done
