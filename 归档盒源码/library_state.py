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


def _read_cursor_payload() -> dict:
    path = cursor_path()
    if not os.path.isfile(path):
        return {"rev": 0, "legacy_rev": 0, "datasets": {}}
    try:
        with open(path, encoding="utf-8") as handle:
            data = json.load(handle)
    except (OSError, json.JSONDecodeError, TypeError, ValueError):
        return {"rev": 0, "legacy_rev": 0, "datasets": {}}
    if not isinstance(data, dict):
        return {"rev": 0, "legacy_rev": 0, "datasets": {}}
    if "datasets" not in data:
        rev = max(0, int(data.get("rev") or 0))
        return {"rev": rev, "legacy_rev": rev, "datasets": {}}
    data.setdefault("rev", int(data.get("legacy_rev") or 0))
    data.setdefault("legacy_rev", int(data.get("rev") or 0))
    if not isinstance(data.get("datasets"), dict):
        data["datasets"] = {}
    return data


def _write_cursor_payload(data: dict) -> None:
    path = cursor_path()
    parent = os.path.dirname(path)
    if parent:
        os.makedirs(parent, exist_ok=True)
    temporary = path + ".tmp"
    with open(temporary, "w", encoding="utf-8") as handle:
        json.dump(data, handle, ensure_ascii=False)
        handle.write("\n")
        handle.flush()
        os.fsync(handle.fileno())
    os.replace(temporary, path)


def load_cursor() -> int:
    path = cursor_path()
    if not os.path.isfile(path):
        return 0
    try:
        data = _read_cursor_payload()
        return max(0, int(data.get("rev") or 0))
    except (OSError, json.JSONDecodeError, TypeError, ValueError, AttributeError):
        return 0


def save_cursor(rev: int) -> None:
    data = _read_cursor_payload()
    data["rev"] = max(0, int(rev))
    data["legacy_rev"] = data["rev"]
    data.setdefault("datasets", {})
    _write_cursor_payload(data)


def legacy_cursor() -> int:
    """升级前的全局游标。绑定新空间时保留它，不自动套到新数据集上。"""
    data = _read_cursor_payload()
    return max(0, int(data.get("legacy_rev") or 0))


def cursor_for_dataset(dataset_id: str) -> int:
    data = _read_cursor_payload()
    item = data.get("datasets", {}).get(dataset_id) or {}
    if not isinstance(item, dict):
        return 0
    try:
        return max(0, int(item.get("rev") or 0))
    except (TypeError, ValueError):
        return 0


def save_dataset_cursor(dataset_id: str, rev: int, *, space_id: str = "", root: str = "") -> None:
    data = _read_cursor_payload()
    if "legacy_rev" not in data:
        data["legacy_rev"] = int(data.get("rev") or 0)
    datasets = data.setdefault("datasets", {})
    datasets[dataset_id] = {
        "rev": max(0, int(rev)),
        "space_id": space_id,
        "root": root,
    }
    _write_cursor_payload(data)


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


def binding_path() -> str:
    return os.path.join(app_data_dir(), "library", "binding.json")


def load_binding() -> dict | None:
    path = binding_path()
    if not os.path.isfile(path):
        return None
    try:
        with open(path, encoding="utf-8") as handle:
            data = json.load(handle)
    except (OSError, json.JSONDecodeError, UnicodeError):
        return None
    if not isinstance(data, dict):
        return None
    space_id = data.get("space_id")
    root = data.get("root")
    dataset_id = data.get("dataset_id")
    if not all(isinstance(item, str) and item for item in (space_id, root, dataset_id)):
        return None
    if not data.get("confirmed"):
        return None
    return {
        "space_id": space_id,
        "root": root,
        "dataset_id": dataset_id,
        "dataset_name": str(data.get("dataset_name") or "我的资料库"),
        "confirmed": True,
    }


def save_binding(space_id: str, root: str, dataset_id: str, dataset_name: str) -> dict:
    path = binding_path()
    parent = os.path.dirname(path)
    if parent:
        os.makedirs(parent, exist_ok=True)
    payload = {
        "space_id": space_id,
        "root": os.path.abspath(root),
        "dataset_id": dataset_id,
        "dataset_name": dataset_name or "我的资料库",
        "confirmed": True,
    }
    temporary = path + ".tmp"
    with open(temporary, "w", encoding="utf-8") as handle:
        json.dump(payload, handle, ensure_ascii=False)
        handle.write("\n")
        handle.flush()
        os.fsync(handle.fileno())
    os.replace(temporary, path)
    return payload


def receipts_path() -> str:
    return os.path.join(app_data_dir(), "library", "receipts.json")


def load_receipts() -> list[dict]:
    path = receipts_path()
    if not os.path.isfile(path):
        return []
    try:
        with open(path, encoding="utf-8") as handle:
            data = json.load(handle)
    except (OSError, json.JSONDecodeError, UnicodeError):
        return []
    if not isinstance(data, list):
        return []
    items = []
    for item in data:
        if not isinstance(item, dict):
            continue
        if not all(isinstance(item.get(key), str) and item.get(key)
                   for key in ("path", "content_id", "node_id")):
            continue
        items.append({
            "path": item["path"],
            "content_id": item["content_id"],
            "node_id": item["node_id"],
        })
    return items


def save_receipts(items: list[dict]) -> None:
    path = receipts_path()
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


def remember_receipt(path: str, content_id: str, node_id: str) -> None:
    items = [
        item for item in load_receipts()
        if not (item["path"] == path and item["content_id"] == content_id)
    ]
    items.append({"path": path, "content_id": content_id, "node_id": node_id})
    save_receipts(items)


def drop_receipt(path: str, content_id: str) -> None:
    save_receipts([
        item for item in load_receipts()
        if not (item["path"] == path and item["content_id"] == content_id)
    ])


def pending_receipt(path: str, content_id: str) -> dict | None:
    for item in load_receipts():
        if item["path"] == path and item["content_id"] == content_id:
            return item
    return None
