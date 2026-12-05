"""任务状态快照。

界面只读这里的最后一份快照：不重新扫描目录，不等待网络。
时钟用单调时间。处理量或阶段变化才算进展；界面心跳只说明窗口还在处理事件。
"""

from __future__ import annotations

import os
import re
import subprocess
import time
from dataclasses import dataclass, replace

STALE_AFTER_S = 8.0

STAGES = {
    "enumerate": {"label": "扫描中", "unit": "个文件"},
    "protect": {"label": "检查保护范围", "unit": "个目录"},
    "sort": {"label": "整理扫描结果", "unit": "个文件"},
    "cache": {"label": "读取缓存", "unit": "项"},
    "prefs": {"label": "读取偏好", "unit": "项"},
    "extract": {"label": "读取正文", "unit": "个文件"},
    "ocr": {"label": "识别图片文字", "unit": "个文件"},
    "fingerprint": {"label": "计算指纹", "unit": "个文件"},
    "ai": {"label": "等待 AI 响应", "unit": "个文件"},
    "preview": {"label": "生成预览", "unit": "个文件"},
    "ui": {"label": "刷新预览", "unit": "行"},
    "config_load": {"label": "载入配置", "unit": "项"},
    "config_save": {"label": "保存配置", "unit": "项"},
    "disk": {"label": "等待磁盘读取", "unit": "字节"},
    "download": {"label": "下载模型", "unit": "字节"},
    "trial": {"label": "试跑本地模型", "unit": "次"},
    "other": {"label": "处理中", "unit": "项"},
}

_LABEL_RULES = (
    ("识别图片", "ocr"),
    ("读取正文", "extract"),
    ("读取缓存", "cache"),
    ("读取偏好", "prefs"),
    ("载入配置", "config_load"),
    ("保存配置", "config_save"),
    ("计算指纹", "fingerprint"),
    ("等待 AI", "ai"),
    ("补充分类", "ai"),
    ("生成预览", "preview"),
    ("生成计划", "preview"),
    ("刷新预览", "ui"),
    ("检查保护", "protect"),
    ("整理扫描", "sort"),
    ("扫描", "enumerate"),
    ("磁盘", "disk"),
    ("下载", "download"),
    ("试跑", "trial"),
)

_KIND_LABELS = {
    "scan": "扫描",
    "plan": "生成分类预览",
    "execute": "整理",
    "undo": "撤销",
    "recover": "核对恢复",
    "duplicates": "核对重复文件",
    "config_load": "载入配置",
    "config_save": "保存配置",
    "prefs": "读取偏好",
    "download": "下载模型",
}

_PATH_RE = re.compile(r"(?:[A-Za-z]:\\|\\\\|/Users/|/)[^\s，。；\n]{2,}")
_SECRET_RE = re.compile(
    r"(?:sk-[A-Za-z0-9_\-]{6,}|Bearer\s+\S+|api[_-]?key\s*[=:]\s*\S+)",
    re.IGNORECASE,
)

_commit_cache: str | None = None


def stage_id_from_label(text: str) -> str:
    raw = text or ""
    for needle, stage_id in _LABEL_RULES:
        if needle in raw:
            return stage_id
    return "other" if raw else "enumerate"


def stage_label(stage_id: str) -> str:
    meta = STAGES.get(stage_id)
    return meta["label"] if meta else stage_id or "处理中"


def redact(text: str) -> str:
    """诊断和界面错误里去掉路径与密钥。"""
    cleaned = _SECRET_RE.sub("[已省略]", text or "")
    cleaned = _PATH_RE.sub("[路径已省略]", cleaned)
    return cleaned.strip()


def safe_error_code(error: str) -> str:
    """诊断只保留固定说法。原始报错留在本地日志，不进摘要，也不外发。"""
    text = (error or "").strip()
    if not text:
        return "无"
    lowered = text.lower()
    if "permission" in lowered or "access is denied" in lowered or "权限" in text:
        return "没有权限"
    if "no space" in lowered or "磁盘空间" in text:
        return "磁盘空间不足"
    if "cancel" in lowered or "取消" in text:
        return "已取消"
    if "timeout" in lowered or "timed out" in lowered or "超时" in text:
        return "等待超时"
    return "任务失败"


def format_elapsed(seconds: float) -> str:
    whole = max(0, int(seconds))
    if whole < 60:
        return f"{whole} 秒"
    minutes, secs = divmod(whole, 60)
    if minutes < 60:
        return f"{minutes} 分 {secs} 秒"
    hours, minutes = divmod(minutes, 60)
    return f"{hours} 小时 {minutes} 分"


def source_commit() -> str:
    global _commit_cache
    if _commit_cache is not None:
        return _commit_cache
    env = os.environ.get("ARCHIVEBOX_COMMIT", "").strip()
    if env:
        _commit_cache = env.split()[0][:40]
        return _commit_cache
    try:
        out = subprocess.check_output(
            ["git", "rev-parse", "--short", "HEAD"],
            cwd=os.path.dirname(os.path.abspath(__file__)),
            stderr=subprocess.DEVNULL,
            timeout=1,
            text=True,
        )
        _commit_cache = (out.strip() or "未知")[:40]
    except (OSError, subprocess.SubprocessError):
        _commit_cache = "未知"
    return _commit_cache


@dataclass
class TaskView:
    task_id: str = ""
    kind: str = ""
    stage_id: str = ""
    stage_label: str = ""
    current: int = 0
    total: int = 0
    unit: str = ""
    started_mono: float = 0.0
    last_progress_mono: float = 0.0
    last_event_mono: float = 0.0
    ui_heartbeat_mono: float = 0.0
    wait_reason: str = ""
    cancel_state: str = ""
    cancelable: bool = False
    outcome: str = "idle"
    error: str = ""
    running: bool = False
    byte_read: int = 0
    byte_total: int = 0
    generation: int = 0

    @property
    def has_task(self) -> bool:
        return bool(self.task_id)


class TaskLedger:
    """当前任务与最近一次终态。过期的 task_id 直接丢弃。"""

    def __init__(self):
        self.current: TaskView | None = None
        self.last: TaskView | None = None
        self._seq = 0

    def begin(
        self,
        *,
        kind: str,
        stage_label: str = "",
        stage_id: str = "",
        total: int = 0,
        cancelable: bool = False,
        now: float | None = None,
    ) -> str:
        now = time.monotonic() if now is None else now
        if self.current is not None and self.current.running:
            pending = self.current.outcome if self.current.outcome not in ("", "running") else "completed"
            if self.current.cancel_state == "requested" and pending == "completed":
                pending = "cancelled"
            self.finish(pending, self.current.error, now=now)
        self._seq += 1
        stage_id = stage_id or stage_id_from_label(stage_label)
        meta = STAGES.get(stage_id, STAGES["other"])
        label = stage_label.strip() or meta["label"]
        if stage_id in STAGES and not stage_label.strip():
            label = meta["label"]
        view = TaskView(
            task_id=f"t{self._seq}",
            kind=kind,
            stage_id=stage_id,
            stage_label=label,
            current=0,
            total=max(0, int(total or 0)),
            unit=meta["unit"],
            started_mono=now,
            last_progress_mono=now,
            last_event_mono=now,
            ui_heartbeat_mono=now,
            cancelable=bool(cancelable),
            outcome="running",
            running=True,
            generation=self._seq,
            wait_reason="ai" if stage_id == "ai" else ("disk" if stage_id == "disk" else ""),
        )
        self.current = view
        return view.task_id

    def note(
        self,
        *,
        task_id: str = "",
        stage_id: str = "",
        stage_label: str = "",
        current: int | None = None,
        total: int | None = None,
        unit: str = "",
        wait_reason: str | None = None,
        now: float | None = None,
    ) -> bool:
        view = self.current
        if view is None or not view.running:
            return False
        if task_id and task_id != view.task_id:
            return False
        now = time.monotonic() if now is None else now
        progressed = False
        if stage_label and not stage_id:
            stage_id = stage_id_from_label(stage_label)
        if stage_id and stage_id != view.stage_id:
            meta = STAGES.get(stage_id, STAGES["other"])
            view.stage_id = stage_id
            view.stage_label = stage_label.strip() or meta["label"]
            view.unit = unit or meta["unit"]
            if stage_id == "ai":
                view.wait_reason = "ai"
            elif stage_id == "disk":
                view.wait_reason = "disk"
            elif view.wait_reason in {"ai", "disk"}:
                view.wait_reason = ""
            progressed = True
        elif stage_label and stage_label.strip() and stage_label.strip() != view.stage_label:
            view.stage_label = stage_label.strip()
            progressed = True
        if unit:
            view.unit = unit
        if current is not None and int(current) != view.current:
            view.current = int(current)
            progressed = True
        if total is not None and int(total) != view.total:
            view.total = max(0, int(total))
            progressed = True
        if wait_reason is not None and wait_reason != view.wait_reason:
            view.wait_reason = wait_reason
            progressed = True
        view.last_event_mono = now
        if progressed:
            view.last_progress_mono = now
        return True

    def note_bytes(self, read: int, size: int, *, task_id: str = "", now: float | None = None) -> bool:
        view = self.current
        if view is None or not view.running:
            return False
        if task_id and task_id != view.task_id:
            return False
        now = time.monotonic() if now is None else now
        read = max(0, int(read))
        size = max(0, int(size))
        if read != view.byte_read or size != view.byte_total:
            view.last_progress_mono = now
        view.byte_read = read
        view.byte_total = size
        view.last_event_mono = now
        return True

    def note_ui(self, now: float | None = None) -> None:
        """窗口处理了事件。不改最近进展时间。"""
        view = self.current
        if view is None or not view.running:
            return
        view.ui_heartbeat_mono = time.monotonic() if now is None else now

    def request_cancel(self, *, task_id: str = "") -> bool:
        view = self.current
        if view is None or not view.running:
            return False
        if task_id and task_id != view.task_id:
            return False
        view.cancel_state = "requested"
        return True

    def finish(self, outcome: str, error: str = "", *, task_id: str = "", now: float | None = None) -> bool:
        view = self.current
        if view is None or not view.running:
            return False
        if task_id and task_id != view.task_id:
            return False
        now = time.monotonic() if now is None else now
        outcome = outcome if outcome in {"completed", "failed", "cancelled"} else "failed"
        view.running = False
        view.outcome = outcome
        view.error = error or ""
        view.last_event_mono = now
        if outcome == "cancelled":
            view.cancel_state = "cancelled"
        self.last = view
        self.current = None
        return True

    def view(self) -> TaskView:
        src = self.current if self.current is not None and self.current.running else self.last
        if src is None:
            return TaskView()
        return replace(src)


def render_status(view: TaskView, now: float, *, stale_after: float = STALE_AFTER_S) -> tuple[str, str]:
    """返回 (摘要, 补充说明)。没有依据时不写百分比，也不把沉默说成仍在前进。"""
    if not view.has_task or view.outcome == "idle":
        return "空闲", "还没有任务记录"

    age = max(0.0, now - view.last_progress_mono) if view.last_progress_mono else 0.0
    elapsed = max(0.0, now - view.started_mono) if view.started_mono else 0.0
    kind = _KIND_LABELS.get(view.kind, view.kind or "任务")

    if view.running:
        if view.cancel_state == "requested":
            headline = "已请求取消，正在等待当前读取返回"
        elif view.wait_reason == "ai":
            headline = "等待 AI 响应"
        elif view.wait_reason == "disk":
            headline = "等待磁盘读取"
        elif view.wait_reason == "parse":
            headline = "等待文档解析"
        elif age >= stale_after:
            headline = f"最近进度在 {int(age)} 秒前，暂未收到新进度"
        elif view.stage_id == "enumerate" and view.total <= 0:
            headline = f"扫描中 · 已发现 {view.current:,} 个文件"
        else:
            headline = f"正在{view.stage_label or kind}"
        bits = []
        if view.total > 0:
            bits.append(f"已处理 {view.current:,} / {view.total:,} {view.unit or '项'}")
        elif view.current:
            bits.append(f"已发现 {view.current:,} {view.unit or '项'}")
        bits.append(f"已用 {format_elapsed(elapsed)}")
        if view.byte_total > 0:
            bits.append(f"当前文件已读 {view.byte_read:,} / {view.byte_total:,} 字节")
        detail = " · ".join(bits)
        if age >= 1:
            detail += f"\n最近进度 {int(age)} 秒前"
        if view.ui_heartbeat_mono and now - view.ui_heartbeat_mono < 2:
            detail += "\n窗口刚刚处理了界面事件。这不代表后台又前进了一步"
        if view.cancel_state == "requested":
            detail += "\n后台确认退出后才会显示已取消"
        elif age >= stale_after:
            detail += "\n可以查看详情，或在支持的阶段请求取消"
        elif view.cancelable:
            detail += "\n可以请求取消"
        return headline, detail

    stage = view.stage_label or kind
    if view.outcome == "failed":
        headline = f"失败 · 最后阶段：{stage} · {safe_error_code(view.error)}"
        return headline, "可以重试。失败不会把未保存的草稿写成已生效配置"
    if view.outcome == "cancelled":
        return f"已取消 · 最后阶段：{stage}", "可以重新开始。已经取消的结果不会拿去执行"
    count = ""
    if view.total > 0:
        count = f" · {view.current:,} / {view.total:,} {view.unit or '项'}"
    elif view.current:
        count = f" · {view.current:,} {view.unit or '项'}"
    return f"已完成 · {stage}{count}", "最近一次任务已结束"


def diagnostic_summary(view: TaskView, *, commit: str, system: str, now: float) -> str:
    """默认脱敏。不含路径、正文、密钥或请求体。"""
    age = 0
    if view.last_progress_mono:
        age = max(0, int(now - view.last_progress_mono))
    elapsed = 0
    if view.started_mono:
        elapsed = max(0, int(now - view.started_mono))
    total = str(view.total) if view.total > 0 else "未知"
    lines = [
        f"提交 {redact(commit or '未知')}",
        f"系统 {redact(system or '未知')}",
        f"任务 {view.kind or '无'}",
        f"状态 {view.outcome or '空闲'}",
        f"阶段 {view.stage_id or '-'}",
        f"计数 {view.current}/{total} {view.unit or ''}".rstrip(),
        f"已用秒 {elapsed}",
        f"最近进度秒 {age}",
        f"等待 {view.wait_reason or '无'}",
        f"取消 {view.cancel_state or '无'}",
        f"错误码 {safe_error_code(view.error)}",
    ]
    return "\n".join(lines)
