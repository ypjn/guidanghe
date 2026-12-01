"""放置代理自己的状态。打开时间不放进用户文件夹。"""

from __future__ import annotations

import json
import os
import sqlite3

from scheme_store import app_data_dir


def opens_db_path() -> str:
    return os.path.join(app_data_dir(), "library", "opens.db")


def heat_db_path() -> str:
    return os.path.join(app_data_dir(), "library", "heat.db")


def _heat_conn() -> sqlite3.Connection:
    path = heat_db_path()
    parent = os.path.dirname(path)
    if parent:
        os.makedirs(parent, exist_ok=True)
    conn = sqlite3.connect(path)
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS pins (
            node_id TEXT PRIMARY KEY
        )
        """
    )
    return conn


def pin_node(node_id: str) -> None:
    conn = _heat_conn()
    try:
        conn.execute("INSERT OR IGNORE INTO pins(node_id) VALUES (?)", (node_id,))
        conn.commit()
    finally:
        conn.close()


def unpin_node(node_id: str) -> None:
    conn = _heat_conn()
    try:
        conn.execute("DELETE FROM pins WHERE node_id = ?", (node_id,))
        conn.commit()
    finally:
        conn.close()


def is_pinned(node_id: str) -> bool:
    if not os.path.isfile(heat_db_path()):
        return False
    conn = _heat_conn()
    try:
        row = conn.execute(
            "SELECT 1 FROM pins WHERE node_id = ?",
            (node_id,),
        ).fetchone()
    finally:
        conn.close()
    return row is not None


def record_open(node_id: str, opened_at: str) -> None:
    path = opens_db_path()
    parent = os.path.dirname(path)
    if parent:
        os.makedirs(parent, exist_ok=True)
    conn = sqlite3.connect(path)
    try:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS opens (
                node_id TEXT NOT NULL,
                opened_at TEXT NOT NULL
            )
            """
        )
        conn.execute(
            "INSERT INTO opens(node_id, opened_at) VALUES (?, ?)",
            (node_id, opened_at),
        )
        conn.commit()
    finally:
        conn.close()


def cursor_path() -> str:
    return os.path.join(app_data_dir(), "library", "cursor.json")


def load_cursor() -> int:
    path = cursor_path()
    if not os.path.isfile(path):
        return 0
    try:
        with open(path, encoding="utf-8") as handle:
            data = json.load(handle)
        return max(0, int(data.get("rev") or 0))
    except (OSError, json.JSONDecodeError, TypeError, ValueError, AttributeError):
        return 0


def save_cursor(rev: int) -> None:
    path = cursor_path()
    parent = os.path.dirname(path)
    if parent:
        os.makedirs(parent, exist_ok=True)
    temporary = path + ".tmp"
    with open(temporary, "w", encoding="utf-8") as handle:
        json.dump({"rev": max(0, int(rev))}, handle)
        handle.write("\n")
        handle.flush()
        os.fsync(handle.fileno())
    os.replace(temporary, path)


def conflicts_path() -> str:
    return os.path.join(app_data_dir(), "library", "conflicts.json")


def load_pending_conflicts() -> list[dict]:
    """还没选定的内容冲突。游标往前走之后，靠这份记录再次列出来。"""
    path = conflicts_path()
    if not os.path.isfile(path):
        return []
    try:
        with open(path, encoding="utf-8") as handle:
            data = json.load(handle)
    except (OSError, json.JSONDecodeError, UnicodeError):
        return []
    if not isinstance(data, list):
        return []
    items: list[dict] = []
    for item in data:
        if not isinstance(item, dict):
            continue
        node_id = item.get("node_id")
        incumbent = item.get("incumbent")
        incoming = item.get("incoming")
        if (isinstance(node_id, str) and node_id
                and isinstance(incumbent, str) and incumbent
                and isinstance(incoming, str) and incoming):
            items.append({
                "node_id": node_id,
                "incumbent": incumbent,
                "incoming": incoming,
            })
    return items


def save_pending_conflicts(items: list[dict]) -> None:
    path = conflicts_path()
    parent = os.path.dirname(path)
    if parent:
        os.makedirs(parent, exist_ok=True)
    temporary = path + ".tmp"
    with open(temporary, "w", encoding="utf-8") as handle:
        json.dump(items, handle, ensure_ascii=False)
        handle.write("\n")
        handle.flush()
        os.fsync(handle.fileno())
    os.replace(temporary, path)


def drop_pending_conflict(node_id: str) -> None:
    save_pending_conflicts([
        item for item in load_pending_conflicts() if item["node_id"] != node_id
    ])


def opens_for(node_id: str) -> list[str]:
    path = opens_db_path()
    if not os.path.isfile(path):
        return []
    conn = sqlite3.connect(path)
    try:
        rows = conn.execute(
            "SELECT opened_at FROM opens WHERE node_id=? ORDER BY rowid",
            (node_id,),
        ).fetchall()
    finally:
        conn.close()
    return [row[0] for row in rows]
