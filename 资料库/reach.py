"""选择资料库服务的监听地址。穿透由 Tailscale 完成，这里只绑定它给出的地址。"""

from __future__ import annotations

import ipaddress
import subprocess
from collections.abc import Callable

from 资料库.blocks import LibraryError
from 资料库.server import listen_host_allowed

TAILSCALE_NET = ipaddress.ip_network("100.64.0.0/10")
_WILDCARD_MESSAGE = "只接受明确写出的监听地址。0.0.0.0 和 :: 仅在容器设置 LIBRARY_ALLOW_ANY_HOST=1 后可用。"


def parse_tailscale_ipv4(text: str) -> str:
    found: list[str] = []
    for raw in text.splitlines():
        line = raw.strip()
        if not line:
            continue
        try:
            address = ipaddress.ip_address(line)
        except ValueError as exc:
            raise LibraryError("tailscale ip -4 的输出不是 IP 地址") from exc
        if not isinstance(address, ipaddress.IPv4Address) or address not in TAILSCALE_NET:
            raise LibraryError("tailscale ip -4 返回的不是 Tailscale 的 IPv4 地址")
        found.append(str(address))
    if len(found) != 1:
        raise LibraryError("需要恰好一个 Tailscale IPv4 地址")
    return found[0]


def read_tailscale_ipv4(run: Callable[[list[str]], str] | None = None) -> str:
    if run is None:
        run = _run_tailscale
    try:
        output = run(["tailscale", "ip", "-4"])
    except LibraryError:
        raise
    except OSError as exc:
        raise LibraryError("找不到 tailscale 命令") from exc
    return parse_tailscale_ipv4(output)


def resolve_listen_host(
    host: str | None,
    *,
    tailscale: bool,
    run: Callable[[list[str]], str] | None = None,
    environ: dict | None = None,
) -> str:
    if tailscale and host is not None:
        raise LibraryError("--tailscale 和 --host 只能选一个")
    chosen = read_tailscale_ipv4(run) if tailscale else (host or "127.0.0.1")
    if not listen_host_allowed(chosen, environ):
        if chosen in {"0.0.0.0", "::"}:
            raise LibraryError(_WILDCARD_MESSAGE)
        raise LibraryError("拒绝监听该地址")
    return chosen


def _run_tailscale(args: list[str]) -> str:
    try:
        completed = subprocess.run(args, check=False, capture_output=True, text=True, timeout=5)
    except subprocess.TimeoutExpired as exc:
        raise LibraryError("tailscale ip -4 超时") from exc
    if completed.returncode != 0:
        detail = (completed.stderr or completed.stdout).strip()
        raise LibraryError(detail or "tailscale ip -4 失败")
    return completed.stdout
