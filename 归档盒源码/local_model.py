"""本机 Ollama 的检测、推荐、下载和试跑。

探测只读本机信息，不改已有模型目录，也不在用户确认前调用下载接口。
体积是参考值；界面上的字节以官方流式事件为准。续传和暂停未在本机验证，不对外承诺。
"""

from __future__ import annotations

import json
import os
import platform
import shutil
import subprocess
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field

from ai_fallback import loopback_host

OLLAMA_ORIGIN = "http://127.0.0.1:11434"
OLLAMA_TAGS = OLLAMA_ORIGIN + "/api/tags"
OLLAMA_VERSION = OLLAMA_ORIGIN + "/api/version"
OLLAMA_PULL = OLLAMA_ORIGIN + "/api/pull"
OLLAMA_GENERATE = OLLAMA_ORIGIN + "/api/generate"
LOOPBACK_CHAT = OLLAMA_ORIGIN + "/v1"

INSTALL_DOCS = {
    "Darwin": "https://docs.ollama.com/macos",
    "Windows": "https://docs.ollama.com/windows",
    "Linux": "https://docs.ollama.com/linux",
}
INSTALL_ENTRY = {
    "Darwin": "https://ollama.com/download",
    "Windows": "https://ollama.com/download",
    "Linux": "https://ollama.com/download",
}

TRIAL_PROMPT = "请用一句话回答：本地试跑成功。"
PROBE_TTL_S = 30.0
# 版本和模型列表应很快返回。Ollama 没开时不要让「检测这台电脑」空等。
PROBE_HTTP_TIMEOUT_S = 8.0
# 下载流和试跑生成。第一次把模型载入显卡时，整段生成结束前可能几十秒没有字节；
# 2026-12-05 在拯救者上大约 48 秒才返回。短超时会在出字前断开。
JOB_HTTP_TIMEOUT_S = 120.0


@dataclass(frozen=True)
class ModelCandidate:
    tag: str
    label: str
    reference_bytes: int
    min_ram_bytes: int
    note: str


CANDIDATES = (
    ModelCandidate(
        "qwen3:1.7b",
        "轻量中文模型",
        1_400_000_000,
        4 * 1024 ** 3,
        "参考体积来自 Ollama 模型库的公开清单，不是本机实测。上下文上限未在本机核实。",
    ),
    ModelCandidate(
        "qwen3:4b",
        "稍大的中文模型",
        2_600_000_000,
        8 * 1024 ** 3,
        "参考体积来自 Ollama 模型库的公开清单。默认不作为推荐，除非本机内存足够且用户改选。",
    ),
)


@dataclass
class MachineProbe:
    system: str
    arch: str
    ram_bytes: int | None
    vram_bytes: int | None
    vram_note: str
    gpu_count: int | None
    disk_free_bytes: int | None
    disk_path_note: str
    apple_unified: bool
    ram_available_bytes: int | None = None
    model_dir: str = ""


@dataclass
class OllamaState:
    reachable: bool
    version: str = ""
    models: list[str] = field(default_factory=list)
    error: str = ""


@dataclass
class Recommendation:
    candidate: ModelCandidate | None
    reason: str
    reuse: bool
    blocked: str
    disk_free_bytes: int | None
    installed: list[str]


@dataclass
class PullState:
    status: str = ""
    completed: int = 0
    total: int = 0
    error: str = ""
    success: bool = False
    layers: dict = field(default_factory=dict)


def _sysctl_int(name: str) -> int | None:
    try:
        out = subprocess.check_output(
            ["sysctl", "-n", name], text=True, timeout=2, stderr=subprocess.DEVNULL)
    except (OSError, subprocess.SubprocessError):
        return None
    try:
        return int(out.strip())
    except ValueError:
        return None


def _windows_memory() -> tuple[int | None, int | None]:
    if platform.system() != "Windows":
        return None, None
    try:
        import ctypes
        class MEMORYSTATUSEX(ctypes.Structure):
            _fields_ = [
                ("dwLength", ctypes.c_ulong),
                ("dwMemoryLoad", ctypes.c_ulong),
                ("ullTotalPhys", ctypes.c_ulonglong),
                ("ullAvailPhys", ctypes.c_ulonglong),
                ("ullTotalPageFile", ctypes.c_ulonglong),
                ("ullAvailPageFile", ctypes.c_ulonglong),
                ("ullTotalVirtual", ctypes.c_ulonglong),
                ("ullAvailVirtual", ctypes.c_ulonglong),
                ("ullAvailExtendedVirtual", ctypes.c_ulonglong),
            ]
        stat = MEMORYSTATUSEX()
        stat.dwLength = ctypes.sizeof(MEMORYSTATUSEX)
        if not ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(stat)):
            return None, None
        return int(stat.ullTotalPhys), int(stat.ullAvailPhys)
    except (AttributeError, OSError, ValueError):
        return None, None


def _darwin_available() -> int | None:
    page = _sysctl_int("hw.pagesize") or 4096
    try:
        out = subprocess.check_output(["vm_stat"], text=True, timeout=2, stderr=subprocess.DEVNULL)
    except (OSError, subprocess.SubprocessError):
        return None
    pages = 0
    seen = False
    for line in out.splitlines():
        if not any(name in line for name in ("Pages free", "Pages inactive", "Pages speculative")):
            continue
        number = line.split(":")[-1].strip().strip(".")
        try:
            pages += int(number)
            seen = True
        except ValueError:
            return None
    if not seen:
        return None
    return pages * page


def _linux_memory() -> tuple[int | None, int | None]:
    total = available = None
    try:
        with open("/proc/meminfo", encoding="utf-8") as handle:
            for line in handle:
                if line.startswith("MemTotal:"):
                    total = int(line.split()[1]) * 1024
                elif line.startswith("MemAvailable:"):
                    available = int(line.split()[1]) * 1024
    except (OSError, ValueError, IndexError):
        return None, None
    return total, available


def resolve_model_dir() -> tuple[str, str]:
    """只接受环境变量或本机已存在的 Ollama 目录。找不到就保持未知。"""
    env = os.environ.get("OLLAMA_MODELS", "").strip()
    if env:
        if os.path.isdir(env):
            return os.path.abspath(env), "环境变量 OLLAMA_MODELS"
        return "", "模型目录未知"
    home = os.path.expanduser("~")
    default = os.path.join(home, ".ollama", "models")
    if os.path.isdir(default):
        return default, "本机默认模型目录"
    parent = os.path.join(home, ".ollama")
    if os.path.isdir(parent):
        return parent, "本机 Ollama 目录"
    return "", "模型目录未知"


def probe_machine(disk_path: str = "") -> MachineProbe:
    """只读系统、架构、内存和模型目录所在卷。读不到就标未知，不用当前文件夹代替。"""
    system = platform.system() or "未知"
    arch = platform.machine() or "未知"
    ram = None
    available = None
    apple = system == "Darwin"
    if apple:
        ram = _sysctl_int("hw.memsize")
        available = _darwin_available()
    elif system == "Windows":
        ram, available = _windows_memory()
    elif system == "Linux":
        ram, available = _linux_memory()
    if disk_path:
        model_dir = disk_path if os.path.isdir(disk_path) else ""
        disk_note = "指定的模型目录" if model_dir else "模型目录未知"
    else:
        model_dir, disk_note = resolve_model_dir()
    free = None
    if model_dir:
        try:
            free = shutil.disk_usage(model_dir).free
        except OSError:
            free = None
            disk_note = "模型目录剩余空间读不到"
    elif disk_note == "模型目录未知":
        disk_note = "模型目录未知，不能用当前文件夹的剩余空间代替"
    return MachineProbe(
        system=system,
        arch=arch,
        ram_bytes=ram,
        vram_bytes=None,
        vram_note="独显显存读不到" if not apple else "使用 Apple 统一内存，没有单独的显存读数",
        gpu_count=None,
        disk_free_bytes=free,
        disk_path_note=disk_note,
        apple_unified=apple,
        ram_available_bytes=available,
        model_dir=model_dir,
    )


class HttpTransport:
    """测试可替换。默认只访问调用方给出的 URL。

    timeout 用于探测。long_timeout 只用于下载和试跑；不传时与 timeout 相同。
    """

    def __init__(self, timeout: float = 5.0, long_timeout: float | None = None):
        self.timeout = timeout
        self.long_timeout = timeout if long_timeout is None else long_timeout
        self.calls: list[tuple[str, str]] = []

    def get_json(self, url: str) -> dict:
        self.calls.append(("GET", url))
        request = urllib.request.Request(url, method="GET")
        try:
            with urllib.request.urlopen(request, timeout=self.timeout) as response:
                return json.loads(response.read().decode("utf-8"))
        except urllib.error.URLError as exc:
            raise ConnectionError(str(exc.reason)) from exc

    def post_lines(self, url: str, payload: dict):
        self.calls.append(("POST", url))
        body = json.dumps(payload).encode("utf-8")
        request = urllib.request.Request(url, data=body, method="POST")
        request.add_header("Content-Type", "application/json")
        try:
            with urllib.request.urlopen(request, timeout=self.long_timeout) as response:
                for line in response:
                    text = line.decode("utf-8").strip()
                    if text:
                        yield text
        except urllib.error.URLError as exc:
            raise ConnectionError(str(exc.reason)) from exc


def probe_ollama(transport: HttpTransport | None = None) -> OllamaState:
    transport = transport or HttpTransport(timeout=2.0)
    try:
        version_payload = transport.get_json(OLLAMA_VERSION)
        tags = transport.get_json(OLLAMA_TAGS)
    except (ConnectionError, OSError, ValueError, json.JSONDecodeError) as exc:
        return OllamaState(False, error=str(exc) or "连不上本机 Ollama")
    models = []
    for item in tags.get("models") or []:
        name = str(item.get("name") or item.get("model") or "")
        if name:
            models.append(name)
    return OllamaState(
        True,
        version=str(version_payload.get("version") or ""),
        models=models,
    )


def _fits(candidate: ModelCandidate, probe: MachineProbe) -> str:
    if probe.disk_free_bytes is None:
        return "磁盘剩余空间未知，不能开始下载"
    if probe.disk_free_bytes < int(candidate.reference_bytes * 1.2):
        return "磁盘剩余空间不足以下载这个参考体积"
    available = probe.ram_available_bytes
    total = probe.ram_bytes
    if available is not None and available < candidate.min_ram_bytes:
        return "可用内存低于这个模型的参考要求"
    if available is None and total is not None and total < candidate.min_ram_bytes:
        return "总内存低于这个模型的参考要求"
    return ""


def recommend(probe: MachineProbe, ollama: OllamaState, *, prefer: str = "") -> Recommendation:
    """默认推荐最轻的候选。已安装的候选优先复用。显存未知时不升级到更大的模型。"""
    installed = list(ollama.models)
    by_tag = {item.tag: item for item in CANDIDATES}
    reused = next((item for item in CANDIDATES if item.tag in installed), None)
    if prefer:
        chosen = by_tag.get(prefer)
        if chosen is None:
            return Recommendation(
                None, "没有这个候选", False, "未知模型",
                probe.disk_free_bytes, installed)
    elif reused is not None:
        chosen = reused
    else:
        chosen = CANDIDATES[0]
    reuse = chosen.tag in installed
    blocked = "" if reuse else _fits(chosen, probe)
    reasons = [chosen.note]
    if probe.vram_bytes is None:
        reasons.append(probe.vram_note + "，所以优先更轻的候选")
    if probe.gpu_count and probe.gpu_count > 1 and probe.vram_bytes is None:
        reasons.append(f"识别到 {probe.gpu_count} 块显卡，但显存未知")
    if probe.ram_available_bytes is None:
        reasons.append("可用内存读不到，只按总内存作保守判断")
    if probe.ram_bytes is None:
        reasons.append("总内存读不到，不能按显存档位升级推荐")
    if probe.model_dir:
        reasons.append("按模型目录所在磁盘的剩余空间判断")
    else:
        reasons.append("模型目录未知，不能用当前文件夹的剩余空间代替")
    if reuse:
        reasons.append("本机已经有这个模型，先复用，不重复下载")
    if blocked:
        reasons.append(blocked)
    parts = [item.strip().rstrip("。") for item in reasons if item and item.strip()]
    return Recommendation(
        candidate=chosen,
        reason="。".join(parts),
        reuse=reuse,
        blocked=blocked,
        disk_free_bytes=probe.disk_free_bytes,
        installed=installed,
    )


def next_action(ollama: OllamaState, rec: Recommendation) -> str:
    """检测之后的下一步。只有 confirm_download 会在用户点确认后下载。"""
    if not ollama.reachable:
        return "install"
    if rec.candidate is None or rec.blocked:
        return "blocked"
    if rec.reuse:
        return "trial"
    return "confirm_download"


def consume_pull_line(state: PullState, line: str) -> PullState:
    try:
        payload = json.loads(line)
    except json.JSONDecodeError:
        state.error = "下载进度不是可解析的事件"
        state.status = "error"
        return state
    if payload.get("error"):
        state.error = str(payload["error"])
        state.status = "error"
        return state
    status = str(payload.get("status") or "")
    state.status = status
    digest = str(payload.get("digest") or "")
    total = payload.get("total")
    completed = payload.get("completed")
    if digest and isinstance(total, int):
        state.layers[digest] = (int(completed or 0), int(total))
        state.completed = sum(item[0] for item in state.layers.values())
        state.total = sum(item[1] for item in state.layers.values())
    elif isinstance(completed, int) and isinstance(total, int) and not state.layers:
        state.completed = int(completed)
        state.total = int(total)
    state.success = status == "success" and not state.error
    return state


def model_installed(models: list[str], tag: str) -> bool:
    for name in models:
        if name == tag or name.startswith(tag + "-"):
            return True
    return False


def pull_model(tag: str, transport: HttpTransport, *, confirmed: bool, on_progress=None) -> PullState:
    if not confirmed:
        raise PermissionError("还没有确认，不会开始下载")
    state = PullState(status="starting")
    try:
        for line in transport.post_lines(OLLAMA_PULL, {"name": tag, "stream": True}):
            consume_pull_line(state, line)
            if on_progress is not None:
                on_progress(state)
            if state.error:
                break
    except (ConnectionError, OSError) as exc:
        state.error = f"下载过程中连接中断：{exc}"
        state.status = "error"
    return state


def format_pull(state: PullState) -> str:
    if state.total > 0:
        return f"下载模型 · 已收到 {state.completed:,} / {state.total:,} 字节"
    if state.completed:
        return f"下载模型 · 已收到 {state.completed:,} 字节，总量未知"
    return f"下载模型 · {state.status or '正在接收'}"


def trial_model(tag: str, transport: HttpTransport) -> tuple[bool, str]:
    """有实际生成文本才算试跑成功。空回复或连接失败都不是就绪。"""
    try:
        lines = list(transport.post_lines(OLLAMA_GENERATE, {
            "model": tag,
            "prompt": TRIAL_PROMPT,
            "stream": False,
        }))
    except (ConnectionError, OSError) as exc:
        return False, f"试跑没有连上本机服务：{exc}"
    text = ""
    for line in lines:
        try:
            payload = json.loads(line)
        except json.JSONDecodeError:
            continue
        if payload.get("error"):
            return False, str(payload["error"])
        text += str(payload.get("response") or "")
    text = text.strip()
    if not text:
        return False, "已下载，试跑失败"
    return True, text


def assert_local_endpoint(url: str) -> None:
    if not loopback_host(url):
        raise ValueError("本地模型只能使用本机回环地址")


def local_chat_base(url: str = LOOPBACK_CHAT) -> str:
    assert_local_endpoint(url)
    return url


class ProbeCache:
    def __init__(self, ttl: float = PROBE_TTL_S):
        self.ttl = ttl
        self.at = 0.0
        self.machine: MachineProbe | None = None
        self.ollama: OllamaState | None = None

    def get(self, loader, now: float | None = None):
        now = time.monotonic() if now is None else now
        if self.machine is not None and now - self.at < self.ttl:
            return self.machine, self.ollama
        self.machine, self.ollama = loader()
        self.at = now
        return self.machine, self.ollama


def install_url(system: str) -> str:
    return INSTALL_DOCS.get(system) or INSTALL_DOCS["Linux"]
