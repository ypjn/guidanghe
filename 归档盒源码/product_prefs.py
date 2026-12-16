"""
归档盒 — 产品级偏好（应用数据目录 JSON）

外观、引导进度和功能开关与分类配置、AI Key 分开保存。
"""

from __future__ import annotations

import json
import os
from dataclasses import asdict, dataclass
from typing import Any

from scheme_store import app_data_dir

PREFS_FILENAME = "product_prefs.json"
PREFS_VERSION = 1
APPEARANCE_MODES = ("system", "light", "dark")


@dataclass
class ProductPrefs:
    version: int = PREFS_VERSION
    # 用户是否启用文件夹监视。默认关。只在程序运行且已选择空间时生效。
    folder_watch_enabled: bool = False
    folder_watch_note: str = (
        "监视默认关闭。打开后只在本程序运行、且已选择空间时监听该空间。"
        "新文件不会自动移动。"
    )
    # 首次打开引导里点过「跳过」后为 True。旧文件里的同一字段继续有效。
    guide_dont_show: bool = False
    # 已经点过「知道了」的步骤，逗号分隔：choose,scan,review,done。
    guide_seen: str = ""
    # 资料库上传和取回默认关闭。合成测试可单独打开。
    library_trial_enabled: bool = False
    # 联网 AI 首卡看过并离开后为 True。和整理引导的进度分开记。
    network_ai_card_dismissed: bool = False
    # 只记录用户的选择，跟随系统时不写入当前显示的明暗色。
    appearance: str = "system"


def prefs_path() -> str:
    return os.path.join(app_data_dir(), PREFS_FILENAME)


def default_prefs() -> ProductPrefs:
    return ProductPrefs()


def _read_data(path: str) -> dict[str, Any]:
    try:
        with open(path, "r", encoding="utf-8") as fh:
            data = json.load(fh)
    except FileNotFoundError:
        return {}
    except (ValueError, TypeError) as exc:
        raise OSError("偏好文件无法解析，已保留原文件。") from exc
    if not isinstance(data, dict):
        raise OSError("偏好格式不正确，已保留原文件。")
    return data


def load_prefs() -> ProductPrefs:
    try:
        data = _read_data(prefs_path())
    except OSError:
        return default_prefs()
    try:
        version = int(data.get("version") or PREFS_VERSION)
    except (TypeError, ValueError, OverflowError):
        version = PREFS_VERSION
    mode = data.get("appearance")
    return ProductPrefs(
        version=version,
        appearance=mode if mode in APPEARANCE_MODES else "system",
        folder_watch_enabled=bool(data.get("folder_watch_enabled", False)),
        folder_watch_note=str(
            data.get("folder_watch_note")
            or default_prefs().folder_watch_note),
        guide_dont_show=bool(data.get("guide_dont_show", False)),
        guide_seen=str(data.get("guide_seen") or ""),
        library_trial_enabled=bool(data.get("library_trial_enabled", False)),
        network_ai_card_dismissed=bool(data.get("network_ai_card_dismissed", False)),
    )


def save_prefs(prefs: ProductPrefs) -> None:
    if prefs.appearance not in APPEARANCE_MODES:
        raise ValueError("不支持的外观模式")
    path = prefs_path()
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    # 其他版本可能写过额外字段。读取失败时不以默认值覆盖原文件。
    payload = _read_data(path)
    payload.update(asdict(prefs))
    payload["version"] = max(prefs.version, PREFS_VERSION)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(payload, fh, ensure_ascii=False, indent=2)
        fh.write("\n")
    os.replace(tmp, path)


def set_appearance(value: str) -> ProductPrefs:
    if value not in APPEARANCE_MODES:
        raise ValueError("不支持的外观模式")
    prefs = load_prefs()
    prefs.appearance = value
    save_prefs(prefs)
    return prefs


def set_folder_watch_enabled(enabled: bool) -> ProductPrefs:
    prefs = load_prefs()
    prefs.folder_watch_enabled = bool(enabled)
    save_prefs(prefs)
    return prefs


def set_guide_dont_show(flag: bool) -> ProductPrefs:
    prefs = load_prefs()
    prefs.guide_dont_show = bool(flag)
    save_prefs(prefs)
    return prefs


def mark_guide_seen(phase: str) -> ProductPrefs:
    prefs = load_prefs()
    seen = [part for part in prefs.guide_seen.split(",") if part]
    if phase and phase not in seen:
        seen.append(phase)
    prefs.guide_seen = ",".join(seen)
    save_prefs(prefs)
    return prefs


def set_library_trial_enabled(enabled: bool) -> ProductPrefs:
    prefs = load_prefs()
    prefs.library_trial_enabled = bool(enabled)
    save_prefs(prefs)
    return prefs


def set_network_ai_card_dismissed(flag: bool = True) -> ProductPrefs:
    prefs = load_prefs()
    prefs.network_ai_card_dismissed = bool(flag)
    save_prefs(prefs)
    return prefs
