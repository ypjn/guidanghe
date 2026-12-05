"""全局助手的本地判断。

进度和帮助不联网。分类建议只有在用户确认本次文件和字段后才组请求。
模型回复不能直接移动文件；未知文件、越界路径和多余字段一律拒绝。
"""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass, field

ALLOWED_DIRECTIONS = ("课程", "竞赛", "项目", "校园事务", "待定")
ALLOWED_SUGGESTION_KEYS = {"file_id", "direction", "semester", "category", "inner_path", "reason"}
_SAFE_TEXT = re.compile(r"^[^\\/\x00]{1,80}$")


@dataclass
class HelpTopic:
    topic_id: str
    title: str
    steps: list[str]
    action: str
    matches: tuple[str, ...]


HELP_TOPICS = (
    HelpTopic(
        "course",
        "按课程整理",
        (
            "把整理方式改成「按课程再按类型」。",
            "需要时打开「课程关键词」，核对课程名。",
            "重新生成预览。绿色预览核对之后，再点「开始整理」。",
        ),
        "focus_mode",
        ("课程", "按课程"),
    ),
    HelpTopic(
        "undo",
        "撤销上一次整理",
        (
            "打开历史，或使用主窗口的「按批次撤销」。",
            "只放回其中几个文件时，用「按文件撤销」。",
            "撤销只放回这次移动过的文件，不改分类规则。",
        ),
        "open_undo",
        ("撤销",),
    ),
    HelpTopic(
        "preview",
        "先预览再移动",
        (
            "选择文件夹后扫描。",
            "在预览里核对去向和勾选。",
            "点「开始整理」后还会再确认一次。",
        ),
        "focus_scan",
        ("扫描", "预览", "怎么整理", "如何整理"),
    ),
)


@dataclass
class AssistantReply:
    intent: str
    text: str
    action: str = ""
    cloud: bool = False
    payload: dict | None = None
    suggestions: list[dict] = field(default_factory=list)
    hits: list[dict] = field(default_factory=list)


@dataclass(frozen=True)
class SendSnapshot:
    """一次分类发送的不可变清单。界面变化不会改写已经生成的这份。"""

    space_id: str
    plan_token: str
    question: str
    connection_id: str
    include_diagnostic: bool
    diagnostic: str
    files: tuple


@dataclass
class TurnGate:
    token: int = 0
    space_id: str = ""
    config_version: int = 0
    plan_token: str = ""
    connection_id: str = ""

    def begin(
        self,
        space_id: str,
        config_version: int,
        plan_token: str = "",
        connection_id: str = "",
    ) -> int:
        self.token += 1
        self.space_id = space_id or ""
        self.config_version = int(config_version)
        self.plan_token = plan_token or ""
        self.connection_id = connection_id or ""
        return self.token

    def accept(
        self,
        token: int,
        space_id: str,
        config_version: int,
        plan_token: str = "",
        connection_id: str = "",
    ) -> bool:
        return (
            token == self.token
            and (space_id or "") == self.space_id
            and int(config_version) == self.config_version
            and (plan_token or "") == self.plan_token
            and (connection_id or "") == self.connection_id
        )

    def binding(self) -> dict:
        return {
            "space_id": self.space_id,
            "config_version": self.config_version,
            "plan_token": self.plan_token,
            "connection_id": self.connection_id,
        }


def connection_id(settings) -> str:
    """标识当前模型连接。不含密钥正文。"""
    if settings is None:
        return ""
    key = str(getattr(settings, "api_key", "") or "")
    digest = hashlib.sha256(key.encode("utf-8")).hexdigest()[:12] if key else ""
    return "|".join((
        str(getattr(settings, "provider_id", "") or ""),
        str(getattr(settings, "base_url", "") or "").strip(),
        str(getattr(settings, "model", "") or "").strip(),
        "1" if getattr(settings, "enabled", False) else "0",
        digest,
    ))


def connection_label(settings) -> str:
    if settings is None:
        return "还没有配置模型"
    provider = str(getattr(settings, "provider_id", "") or "未命名")
    model = str(getattr(settings, "model", "") or "未选择模型")
    base = str(getattr(settings, "base_url", "") or "").strip()
    return f"{provider} · {model} · {base or '未填写地址'}"


def _file_record(item: dict) -> tuple:
    return (
        str(item.get("file_id") or item.get("rel_path") or ""),
        str(item.get("rel_path") or item.get("file_id") or ""),
        str(item.get("name") or ""),
        int(item.get("size") or 0),
        str(item.get("target") or ""),
    )


def make_send_snapshot(
    *,
    space_id: str,
    plan_token: str,
    question: str,
    settings,
    include_diagnostic: bool,
    diagnostic: str,
    files: list[dict],
) -> SendSnapshot:
    return SendSnapshot(
        space_id=space_id or "",
        plan_token=plan_token or "",
        question=(question or "").strip(),
        connection_id=connection_id(settings),
        include_diagnostic=bool(include_diagnostic),
        diagnostic=diagnostic if include_diagnostic else "",
        files=tuple(_file_record(item) for item in files),
    )


def describe_snapshot(snapshot: SendSnapshot, *, label: str) -> str:
    lines = [
        "这次如果确认，只会发送下面这份清单。",
        f"发送目标：{label}",
        f"问题：{snapshot.question}",
        "字段只有相对路径、文件名、大小和当前目标。",
    ]
    if not snapshot.files:
        lines.append("还没有选中文件。")
    for file_id, rel_path, name, size, target in snapshot.files[:8]:
        lines.append(
            f"· {name or file_id}（{rel_path}，{size} 字节）→ {target or '保持原位'}"
        )
    if len(snapshot.files) > 8:
        lines.append(f"… 另有 {len(snapshot.files) - 8} 个")
    if snapshot.include_diagnostic:
        lines.append("将附带这份诊断摘要：")
        lines.append(snapshot.diagnostic or "（空）")
    else:
        lines.append("不附带诊断。")
    lines.append("点「确认发送」才会发出。再次输入问题不会代替确认。")
    return "\n".join(lines)


def snapshot_payload(snapshot: SendSnapshot) -> dict:
    files = [
        {
            "file_id": file_id,
            "rel_path": rel_path,
            "name": name,
            "size": size,
            "target": target,
        }
        for file_id, rel_path, name, size, target in snapshot.files
    ]
    payload = {"question": snapshot.question, "files": files}
    if snapshot.include_diagnostic and snapshot.diagnostic:
        payload["diagnostic"] = snapshot.diagnostic
    return payload


def classify_intent(text: str) -> str:
    raw = (text or "").strip()
    if any(word in raw for word in (
        "卡了", "卡住", "卡死", "没反应", "进度", "做到哪", "等多久", "什么阶段", "取消了吗",
    )):
        return "status"
    if any(word in raw for word in ("怎么", "如何", "撤销", "帮助")):
        return "help"
    if any(word in raw for word in ("归哪", "建议归", "分到哪", "待定文件")):
        return "classify"
    if any(word in raw for word in ("找", "搜索", "在哪")):
        return "search"
    return "general"


def match_help(text: str) -> HelpTopic | None:
    raw = text or ""
    for topic in HELP_TOPICS:
        if any(word in raw for word in topic.matches):
            return topic
    return HELP_TOPICS[-1] if raw else None


def _files_preview(files: list[dict]) -> str:
    if not files:
        return "还没有选中文件。请先在预览里选中要问的文件。"
    lines = ["将只发送这些已选文件的相对路径、文件名、大小和当前目标："]
    for item in files[:8]:
        lines.append(
            f"· {item.get('name') or item.get('rel_path') or item.get('file_id')}"
            f" → {item.get('target') or '保持原位'}"
        )
    if len(files) > 8:
        lines.append(f"… 另有 {len(files) - 8} 个")
    lines.append("确认后才会发给已配置的模型。不会写入长期偏好，也不会直接移动。")
    return "\n".join(lines)


def build_classify_payload(files: list[dict], question: str, *, diagnostic: str = "") -> dict:
    clean = []
    for item in files:
        file_id = str(item.get("file_id") or item.get("rel_path") or "")
        clean.append({
            "file_id": file_id,
            "rel_path": str(item.get("rel_path") or file_id),
            "name": str(item.get("name") or ""),
            "size": int(item.get("size") or 0),
            "target": str(item.get("target") or ""),
        })
    payload = {"question": question, "files": clean}
    if diagnostic:
        payload["diagnostic"] = diagnostic
    return payload


def validate_suggestion(raw: dict, allowed_ids: set[str]) -> dict:
    if not isinstance(raw, dict):
        raise ValueError("建议不是一条记录")
    extra = set(raw) - ALLOWED_SUGGESTION_KEYS
    if extra:
        raise ValueError("建议包含未授权的字段")
    file_id = str(raw.get("file_id") or "")
    if file_id not in allowed_ids:
        raise ValueError("建议指向这次没有确认的文件")
    direction = str(raw.get("direction") or "")
    if direction not in ALLOWED_DIRECTIONS:
        raise ValueError("方向不在可选范围内")
    for key in ("semester", "category", "inner_path"):
        value = str(raw.get(key) or "")
        if not value:
            continue
        if not _SAFE_TEXT.match(value) or value in {".", ".."}:
            raise ValueError(f"{key} 不能作为目录")
    reason = str(raw.get("reason") or "").replace("\x00", "").strip()
    return {
        "file_id": file_id,
        "direction": direction,
        "semester": str(raw.get("semester") or ""),
        "category": str(raw.get("category") or ""),
        "inner_path": str(raw.get("inner_path") or ""),
        "reason": reason[:240],
    }


def parse_suggestions(text: str, allowed_ids: set[str]) -> list[dict]:
    raw = (text or "").strip()
    if not raw:
        raise ValueError("模型没有返回建议")
    try:
        data = json.loads(raw)
    except json.JSONDecodeError:
        start = raw.find("[")
        end = raw.rfind("]")
        if start < 0 or end <= start:
            raise ValueError("模型没有返回可解析的建议")
        data = json.loads(raw[start:end + 1])
    if isinstance(data, dict):
        data = data.get("suggestions")
    if not isinstance(data, list):
        raise ValueError("建议格式无效")
    return [validate_suggestion(item, allowed_ids) for item in data]


def _search_text(query: str) -> str:
    raw = (query or "").strip()
    for prefix in ("帮我找一下", "帮我找", "找一下", "查找", "搜索", "在哪", "找"):
        if raw.startswith(prefix):
            rest = raw[len(prefix):].strip(" ：:，,")
            return rest or raw
    return raw


def find_in_space(query: str, *, space_id: str, store=None, names: list[str] | None = None) -> dict:
    """只查调用方给出的那一个空间。没有空间就不查。"""
    if not space_id:
        return {
            "ok": False,
            "message": "还没有选定整理空间，不会跨空间查找。",
            "hits": [],
        }
    text = _search_text(query)
    hits = []
    if store is not None and text:
        from content_search import search_files
        from index_store import SearchQuery
        page = search_files(store, SearchQuery(
            text=text, space_ids=[space_id], limit=8, scope="all"))
        for hit in page.hits:
            if getattr(hit, "space_id", "") != space_id:
                continue
            hits.append({
                "file_id": hit.file_id,
                "rel_path": hit.rel_path,
                "name": hit.name or hit.rel_path,
                "space_id": hit.space_id,
            })
    if not hits and names is not None and text:
        for rel in names:
            if text in rel.replace("\\", "/"):
                hits.append({
                    "file_id": rel,
                    "rel_path": rel,
                    "name": rel.split("/")[-1].split("\\")[-1],
                    "space_id": space_id,
                })
                if len(hits) >= 8:
                    break
    if not text:
        return {"ok": False, "message": "要查找的文字还不够明确。", "hits": []}
    if not hits:
        return {"ok": True, "message": "这个空间里没有匹配的文件。", "hits": []}
    return {"ok": True, "message": f"找到 {len(hits)} 个，都在当前空间里。", "hits": hits}


def handle_turn(
    text: str,
    *,
    status_text: str,
    status_detail: str = "",
    space_id: str = "",
    files: list[dict] | None = None,
    confirmed: bool = False,
    include_diagnostic: bool = False,
    diagnostic: str = "",
    store=None,
    names: list[str] | None = None,
) -> AssistantReply:
    """能在本地回答的立即返回。需要云端时 payload 里只有已确认内容，且 cloud=True。"""
    intent = classify_intent(text)
    files = list(files or [])
    if intent == "status":
        body = status_text or "空闲"
        if status_detail:
            body += "\n" + status_detail
        body += "\n这是本机任务记录，没有为此联网。"
        return AssistantReply("status", body)
    if intent == "help":
        topic = match_help(text)
        if topic is None:
            return AssistantReply("help", "可以问怎么扫描、怎么按课程整理，或怎么撤销。")
        steps = "\n".join(f"{i}. {step}" for i, step in enumerate(topic.steps, 1))
        return AssistantReply("help", f"{topic.title}\n{steps}", action=topic.action)
    if intent == "search":
        found = find_in_space(text, space_id=space_id, store=store, names=names)
        lines = [found["message"]]
        for hit in found["hits"]:
            lines.append(f"· {hit['rel_path']}")
        return AssistantReply("search", "\n".join(lines), hits=found["hits"])
    if intent == "classify":
        if not files or not confirmed:
            return AssistantReply("classify", _files_preview(files))
        payload = build_classify_payload(
            files, text, diagnostic=diagnostic if include_diagnostic else "")
        return AssistantReply("classify", "已确认范围，正在请求已配置的模型。", cloud=True, payload=payload)
    payload = {"question": text}
    if include_diagnostic and diagnostic:
        payload["diagnostic"] = diagnostic
    return AssistantReply(
        "general",
        "这个问题会只发送你写下的文字。",
        cloud=True,
        payload=payload,
    )
