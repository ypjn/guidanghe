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
        "manual_edits": 0,
        "recovery": "",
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
        "manual_edits": max(0, int(task.get("manual_edits") or 0)),
        "recovery": sanitize_text(str(task.get("recovery") or ""), 120),
    }


_TEMPLATE_KINDS = {"space", "review", "search", "ask", "draft"}
BUILTIN_TEMPLATES = (
    {
        "id": "builtin-course",
        "title": "按课程整理新增文件",
        "request": "把当前空间新增的课程资料归到现有课程目录，拿不准的先留着",
        "kind": "space",
        "scope_space_id": "",
        "scope_label": "当前打开的整理空间",
        "builtin": True,
    },
    {
        "id": "builtin-pending",
        "title": "复核待定项",
        "request": "复核待定项，证据不足先留在原位",
        "kind": "review",
        "scope_space_id": "",
        "scope_label": "当前预览里的待定文件",
        "builtin": True,
    },
)


def blank_template(
    title: str,
    request: str,
    *,
    scope_space_id: str,
    scope_label: str,
    kind: str,
) -> dict:
    return {
        "id": "tpl-" + uuid.uuid4().hex[:12],
        "title": sanitize_text(title, 24) or "常用任务",
        "request": sanitize_text(request),
        "kind": kind if kind in _TEMPLATE_KINDS else "draft",
        "scope_space_id": str(scope_space_id or ""),
        "scope_label": sanitize_text(scope_label, 40) or "当前空间",
        "builtin": False,
    }


def public_template(item: dict) -> dict:
    """常用任务只留说法和适用范围，不留文件清单、摘录或密钥。"""
    kind = str(item.get("kind") or "draft")
    return {
        "id": str(item.get("id") or ""),
        "title": sanitize_text(str(item.get("title") or ""), 24) or "常用任务",
        "request": sanitize_text(str(item.get("request") or "")),
        "kind": kind if kind in _TEMPLATE_KINDS else "draft",
        "scope_space_id": str(item.get("scope_space_id") or ""),
        "scope_label": sanitize_text(str(item.get("scope_label") or ""), 40),
        "builtin": bool(item.get("builtin", False)),
    }


def repeat_candidates(tasks: list[dict], templates: list[dict]) -> list[dict]:
    saved = {
        (str(item.get("scope_space_id") or ""), sanitize_text(str(item.get("request") or "")))
        for item in templates
    }
    buckets: dict[tuple[str, str], dict] = {}
    for task in tasks:
        request = sanitize_text(str(task.get("request") or ""))
        space_id = str(task.get("space_id") or "")
        if not request or (space_id, request) in saved:
            continue
        key = (space_id, request)
        bucket = buckets.get(key)
        if bucket is None:
            buckets[key] = {
                "request": request,
                "space_id": space_id,
                "space_label": sanitize_text(str(task.get("space_label") or ""), 40),
                "title": sanitize_text(str(task.get("title") or request), 24),
                "count": 1,
            }
        else:
            bucket["count"] += 1
    return [item for item in buckets.values() if item["count"] >= 2]


def usage_summary(tasks: list[dict]) -> dict:
    finished_states = {"succeeded", "failed", "cancelled", "expired"}
    finished = [task for task in tasks if task.get("state") in finished_states]
    succeeded = [task for task in finished if task.get("state") == "succeeded"]
    duration = 0
    edits = 0
    recovery = ""
    for task in tasks:
        edits += max(0, int(task.get("manual_edits") or 0))
        if not recovery and task.get("recovery"):
            recovery = str(task.get("recovery") or "")
        for step in task.get("steps") or []:
            duration += max(0, int(step.get("elapsed_ms") or 0))
    return {
        "finished": len(finished),
        "succeeded": len(succeeded),
        "manual_edits": edits,
        "duration_ms": duration,
        "recovery": recovery,
    }


def usage_text(summary: dict) -> str:
    finished = int(summary.get("finished") or 0)
    if finished <= 0:
        return "还没有可统计的任务结果。"
    duration = int(summary.get("duration_ms") or 0)
    spent = f"{duration / 1000:.1f} 秒" if duration >= 1000 else f"{duration} 毫秒"
    recovery = summary.get("recovery") or "还没有撤销记录"
    return (
        f"本机记录：{finished} 次有结果，成功 {int(summary.get('succeeded') or 0)} 次。"
        f"人工改动 {int(summary.get('manual_edits') or 0)} 处。累计 {spent}。最近恢复：{recovery}"
    )


class WorkbenchStore:
    def __init__(self, path: str | None = None):
        self.path = path or os.path.join(app_data_dir(), _FILE_NAME)

    def load(self) -> list[dict]:
        return self.read()["tasks"]

    def read(self) -> dict:
        empty = {"tasks": [], "templates": []}
        if not os.path.isfile(self.path):
            return empty
        try:
            with open(self.path, "r", encoding="utf-8") as handle:
                data = json.load(handle)
        except (OSError, json.JSONDecodeError):
            return empty
        if not isinstance(data, dict):
            return empty
        rows = data.get("tasks")
        stored = data.get("templates")
        tasks = [public_task(item) for item in rows if isinstance(item, dict)] if isinstance(rows, list) else []
        templates = []
        if isinstance(stored, list):
            for item in stored:
                if isinstance(item, dict) and str(item.get("request") or "").strip():
                    templates.append(public_template(item))
        return {"tasks": tasks, "templates": templates[:20]}

    def save(self, tasks: list[dict], templates: list[dict] | None = None) -> None:
        directory = os.path.dirname(self.path)
        os.makedirs(directory, exist_ok=True)
        stored = []
        for item in templates or []:
            if not isinstance(item, dict):
                continue
            public = public_template(item)
            if public["request"]:
                stored.append(public)
        payload = {
            "version": 2,
            "tasks": [public_task(item) for item in tasks[:40]],
            "templates": stored[:20],
        }
        temporary = self.path + ".tmp"
        with open(temporary, "w", encoding="utf-8") as handle:
            json.dump(payload, handle, ensure_ascii=False, indent=2)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, self.path)
