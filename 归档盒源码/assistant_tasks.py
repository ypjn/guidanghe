"""工作台任务记录。只放在本机应用数据目录，不写密钥、正文或原始请求。"""

from __future__ import annotations

import json
import os
import re
import uuid
from datetime import datetime

from scheme_store import app_data_dir

_SECRET_RE = re.compile(
    r"(?:sk-[A-Za-z0-9_\-]{6,}|Bearer\s+\S+|api[_-]?key\s*[=:]\s*\S+)",
    re.IGNORECASE,
)
_FILE_NAME = "assistant_workbench.json"


def _now() -> str:
    return datetime.now().isoformat(timespec="seconds")


def sanitize_text(text: str, limit: int = 180) -> str:
    cleaned = _SECRET_RE.sub("[已省略]", text or "")
    cleaned = cleaned.replace("\x00", " ").strip()
    if len(cleaned) > limit:
        return cleaned[:limit] + "…"
    return cleaned


def blank_task(title: str, *, space_id: str, space_label: str, provider: str) -> dict:
    stamp = _now()
    return {
        "id": "wb-" + uuid.uuid4().hex[:12],
        "title": sanitize_text(title, 24) or "新任务",
        "space_id": space_id or "",
        "space_label": sanitize_text(space_label, 40),
        "provider": sanitize_text(provider, 40),
        "state": "idle",
        "created": stamp,
        "updated": stamp,
        "request": "",
        "steps": [],
        "refs": [],
        "summary": "",
        "plan_seq": 0,
        "draft_version": 0,
        "valid": True,
    }


def public_task(task: dict) -> dict:
    """落盘字段。引用只留文件名和相对路径，不留摘录。"""
    refs = []
    for item in task.get("refs") or []:
        refs.append({
            "file_id": sanitize_text(str(item.get("file_id") or ""), 120),
            "rel_path": sanitize_text(str(item.get("rel_path") or ""), 160),
            "name": sanitize_text(str(item.get("name") or ""), 80),
        })
    steps = []
    for step in (task.get("steps") or [])[:40]:
        steps.append({
            "action": sanitize_text(str(step.get("action") or ""), 20),
            "status": sanitize_text(str(step.get("status") or ""), 20),
            "elapsed_ms": int(step.get("elapsed_ms") or 0),
            "basis": sanitize_text(str(step.get("basis") or ""), 120),
        })
    return {
        "id": str(task.get("id") or ""),
        "title": sanitize_text(str(task.get("title") or ""), 24) or "新任务",
        "space_id": str(task.get("space_id") or ""),
        "space_label": sanitize_text(str(task.get("space_label") or ""), 40),
        "provider": sanitize_text(str(task.get("provider") or ""), 40),
        "state": str(task.get("state") or "idle"),
        "created": str(task.get("created") or ""),
        "updated": str(task.get("updated") or ""),
        "request": sanitize_text(str(task.get("request") or "")),
        "steps": steps,
        "refs": refs[:30],
        "summary": sanitize_text(str(task.get("summary") or ""), 180),
        "plan_seq": int(task.get("plan_seq") or 0),
        "draft_version": int(task.get("draft_version") or 0),
        "valid": bool(task.get("valid", True)),
    }


class WorkbenchStore:
    def __init__(self, path: str | None = None):
        self.path = path or os.path.join(app_data_dir(), _FILE_NAME)

    def load(self) -> list[dict]:
        if not os.path.isfile(self.path):
            return []
        try:
            with open(self.path, "r", encoding="utf-8") as handle:
                data = json.load(handle)
        except (OSError, json.JSONDecodeError):
            return []
        rows = data.get("tasks") if isinstance(data, dict) else None
        if not isinstance(rows, list):
            return []
        return [public_task(item) for item in rows if isinstance(item, dict)]

    def save(self, tasks: list[dict]) -> None:
        directory = os.path.dirname(self.path)
        os.makedirs(directory, exist_ok=True)
        payload = {"version": 1, "tasks": [public_task(item) for item in tasks[:40]]}
        temporary = self.path + ".tmp"
        with open(temporary, "w", encoding="utf-8") as handle:
            json.dump(payload, handle, ensure_ascii=False, indent=2)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, self.path)
