"""客户端保存的资料库基址。"""

from __future__ import annotations

import json
import os

from 资料库.blocks import LibraryError
from 资料库.client import parse_base_url


def save_endpoint(path: str, base_url: str) -> str:
    host, port = parse_base_url(base_url)
    canonical = f"http://{host}:{port}"
    parent = os.path.dirname(os.path.abspath(path))
    if parent:
        os.makedirs(parent, exist_ok=True)
    temporary = path + ".partial"
    with open(temporary, "w", encoding="utf-8") as handle:
        json.dump({"base_url": canonical}, handle, ensure_ascii=False)
        handle.write("\n")
        handle.flush()
        os.fsync(handle.fileno())
    os.replace(temporary, path)
    return canonical


def load_endpoint(path: str) -> str:
    try:
        with open(path, encoding="utf-8") as handle:
            payload = json.load(handle)
    except (OSError, json.JSONDecodeError, UnicodeError) as exc:
        raise LibraryError("读不到资料库基址") from exc
    if not isinstance(payload, dict) or not isinstance(payload.get("base_url"), str):
        raise LibraryError("资料库基址文件无效")
    host, port = parse_base_url(payload["base_url"])
    return f"http://{host}:{port}"
