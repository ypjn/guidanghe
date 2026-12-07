"""预览按最终去向折叠分组。

把计划里的文件按「整理后要去的顶层文件夹」分组，另外把这次不会移动
（手动保护、已跳过、默认留在原处）的文件收进「留在原处」一组。

分组只在界面上折叠/展开展示，不改变任何勾选，也不改变计划本身。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import List

from planner import TARGET_ROOT

STAY_GROUP_KEY = "stay"
STAY_GROUP_LABEL = "留在原处"
GROUP_LABEL_FORMAT = "{label} · {count} 个"


@dataclass(frozen=True)
class GroupSpec:
    """一个去向分组：key 稳定、label 用于显示、item_indexes 对应 plan.items。"""

    key: str
    label: str
    item_indexes: tuple

    @property
    def count(self) -> int:
        return len(self.item_indexes)

    def format_label(self) -> str:
        return format_group_label(self.label, self.count)


def _target_relative_parts(target_rel_path: str, target_root: str = TARGET_ROOT) -> List[str]:
    raw = str(target_rel_path or "").replace("\\", "/").strip("/")
    if not raw:
        return []
    parts = [part for part in raw.split("/") if part and part != "."]
    # target_rel_path 一般是「_已整理/课程资料/…」，先剥掉目标根那一层。
    root_name = str(target_root or "").replace("\\", "/").strip("/")
    if root_name and parts and parts[0] == root_name:
        parts = parts[1:]
    return parts


def group_key_for_item(item, target_root: str = TARGET_ROOT) -> tuple:
    """返回 (key, label)。不会移动的文件统一归到「留在原处」。"""
    if getattr(item, "skipped", False):
        return STAY_GROUP_KEY, STAY_GROUP_LABEL
    if getattr(item, "action_kind", "") == "keep":
        return STAY_GROUP_KEY, STAY_GROUP_LABEL
    if not getattr(item, "selected", True):
        return STAY_GROUP_KEY, STAY_GROUP_LABEL
    parts = _target_relative_parts(getattr(item, "target_rel_path", ""),
                                  target_root=target_root)
    if not parts:
        return STAY_GROUP_KEY, STAY_GROUP_LABEL
    top = parts[0]
    return "dir:" + top, top


def build_groups(plan, target_root: str = TARGET_ROOT) -> List[GroupSpec]:
    """按最终去向给计划分组；去向按出现顺序排，「留在原处」放最后。"""
    items = list(getattr(plan, "items", []) or [])
    ordered_keys: List[str] = []
    labels = {}
    members = {}
    stay_indexes: List[int] = []
    for index, item in enumerate(items):
        key, label = group_key_for_item(item, target_root=target_root)
        if key == STAY_GROUP_KEY:
            stay_indexes.append(index)
            continue
        if key not in members:
            members[key] = []
            ordered_keys.append(key)
            labels[key] = label
        members[key].append(index)
    groups = [GroupSpec(key=key, label=labels[key],
                        item_indexes=tuple(members[key]))
              for key in ordered_keys]
    if stay_indexes:
        groups.append(GroupSpec(key=STAY_GROUP_KEY, label=STAY_GROUP_LABEL,
                                item_indexes=tuple(stay_indexes)))
    return groups


def format_group_label(label: str, count: int) -> str:
    return GROUP_LABEL_FORMAT.format(label=label, count=count)
