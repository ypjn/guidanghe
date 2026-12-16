"""
归档盒 V0.5 — 执行器、撤销器、中断恢复

核心能力：
1. execute_plan(cancel_event=...) — 逐项执行，每步后检查取消
2. undo_latest_batch() — 撤销最近批次（V0.3/V0.4 已有）
3. recover_batch() — 中断恢复：核对 planned 动作的磁盘实际状态

取消机制（经验 #1976249 教训）：
  后台线程只做计算，主循环用 cancel_event 轮询检查。
  取消在当前文件操作结束后生效（不中断正在进行的 os.rename）。

中断恢复核心核对逻辑：
  对 status=planned 的动作，有三种可能：
  A) src exists + target not exists      → 还没动，保持 planned
  B) src not exists + target exists + sha match → 动了但日志没写 → 补记为 moved
  C) 其他组合                           → 状态不明确 → paused（暂停人工处理）
"""

from __future__ import annotations

import errno
import hashlib
import os
import shutil
import sqlite3
import stat
import sys
import threading
from dataclasses import dataclass, field
from typing import Callable, List, Optional

from planner import (ACTION_KEEP, ACTION_PACKAGE, OrganizePlan, PlanItem,
                      plan_action_kind, plan_target_base)
from double_root import _is_link_like, validate_destination
from volume_identity import probe_volume
from scanner import _is_junction
from storage import (
    Storage, BatchRecord, ActionRecord, CreatedDirRecord,
    STATUS_PLANNED, STATUS_MOVED, STATUS_FAILED, STATUS_SKIPPED,
    STATUS_CANCELLED, STATUS_UNDONE, STATUS_CONFLICT, STATUS_PAUSED,
    BATCH_PLANNING, BATCH_EXECUTING, BATCH_DONE, BATCH_PARTIAL,
    BATCH_CANCELLED, BATCH_CANCELLED_CLEAN, BATCH_RECOVERED_PARTIAL,
    BATCH_UNDONE, BATCH_PARTIAL_UNDONE, BATCH_PARTIAL_FAILED_UNDONE,
    BATCH_PENDING_STATUSES, BATCH_UNDO_NEEDS_CHECK,
)
from safe_root import affected_reason, unsafe_root_reason
from utils import sha256_file, win_long_path, strip_long_prefix

# 执行/撤销期间把状态写库的缓冲大小：同一批次批量写入，避免每项两次 commit。
_DB_FLUSH_EVERY = 20
# 同一进程里卷 UUID 不会变。按设备号缓存，避免每个目录都再调一次 diskutil。
_VOLUME_ID_BY_DEV: dict[int, str] = {}


# ======================== 结果数据类 ========================

@dataclass
class ExecuteResult:
    moved: int = 0
    skipped: int = 0
    failed: int = 0
    cancelled: int = 0
    paused: int = 0
    errors: List[str] = field(default_factory=list)
    batch_id: int = 0
    was_cancelled: bool = False

    @property
    def total(self) -> int:
        return self.moved + self.skipped + self.failed + self.cancelled + self.paused

    def summary(self) -> str:
        parts = [f"成功 {self.moved}"]
        if self.skipped: parts.append(f"跳过 {self.skipped}")
        if self.failed: parts.append(f"失败 {self.failed}")
        if self.cancelled: parts.append(f"取消剩余 {self.cancelled}")
        if self.paused: parts.append(f"暂停 {self.paused}")
        return "/".join(parts)


@dataclass
class UndoResult:
    restored: int = 0
    conflict: int = 0
    errors: int = 0
    errors_list: List[str] = field(default_factory=list)
    conflicts: List[str] = field(default_factory=list)
    notes: List[str] = field(default_factory=list)
    batch_id: int = 0
    # 只撤销勾选的文件时为 True；整批撤销保持 False
    by_file: bool = False
    # S1-02/S1-03：批次状态未确定（planning/executing/planned/paused）时拒绝撤销
    refused: bool = False
    # 用户中途停止：已恢复的留下，未处理的仍是 moved，批次不能标成 undone
    was_cancelled: bool = False
    remaining: int = 0
    needs_reconciliation: bool = False

    @property
    def is_complete(self) -> bool:
        # 完整撤销必须没有拒绝、没有中途停止、没有冲突/错误，并且确实有恢复。
        # 恢复 0 项、或只恢复了一部分就停下，都不能叫完整成功。
        return (not self.refused and not self.was_cancelled
                and self.restored > 0 and self.remaining == 0
                and self.conflict == 0 and self.errors == 0)

    def summary(self) -> str:
        if self.refused:
            return "撤销未执行（已拒绝）"
        if self.needs_reconciliation:
            return f"撤销记录待核对：已放回 {self.restored} 项"
        if self.was_cancelled:
            total = self.restored + self.remaining
            return (f"已停止：恢复 {self.restored}/{total}，"
                    f"剩余 {self.remaining} 项可以继续撤销")
        if self.is_complete:
            return f"完整撤销：恢复 {self.restored} 项"
        if self.restored == 0 and self.conflict == 0 and self.errors == 0:
            return "未恢复任何文件"
        return f"部分撤销：恢复 {self.restored} / 冲突 {self.conflict} / 错误 {self.errors}"


@dataclass
class RecoverResult:
    recovered_moved: int = 0     # 核对后确认已移动成功 → 补记 moved
    still_planned: int = 0       # 还没动，保持 planned
    paused: int = 0              # 状态不明确，暂停人工处理
    batch_id: int = 0
    batch_status_after: str = ""
    report: List[str] = field(default_factory=list)
    undo_check_message: str = ""

    def summary(self) -> str:
        labels = {
            BATCH_PLANNING: "计划中", BATCH_EXECUTING: "执行中",
            BATCH_DONE: "已完成", BATCH_PARTIAL: "部分完成",
            BATCH_CANCELLED: "已取消（有已完成项）",
            BATCH_CANCELLED_CLEAN: "已取消（未移动）",
            BATCH_RECOVERED_PARTIAL: "恢复后仍未确定",
            BATCH_UNDONE: "已撤销",
            BATCH_PARTIAL_UNDONE: "部分撤销",
            BATCH_PARTIAL_FAILED_UNDONE: "部分撤销（有失败）",
            BATCH_UNDO_NEEDS_CHECK: "撤销记录待核对",
        }
        parts = [f"核对批次 #{self.batch_id}"]
        if self.recovered_moved: parts.append(f"补记已移动 {self.recovered_moved}")
        if self.still_planned: parts.append(f"仍未执行 {self.still_planned}")
        if self.paused: parts.append(f"暂停待人工确认 {self.paused}")
        parts.append(
            "批次状态 → " + labels.get(self.batch_status_after,
                                        self.batch_status_after or "未知"))
        return " | ".join(parts)


# ======================== 执行器 ========================

def execute_plan(
    plan: OrganizePlan,
    storage: Storage,
    progress_cb: Optional[Callable[[int, int, str], None]] = None,
    cancel_event: Optional[threading.Event] = None,
) -> ExecuteResult:
    """
    执行固定整理计划。支持取消（cancel_event）。

    前置条件：存在被中断（planning/executing）的批次时拒绝开始，
    必须先恢复或撤销该批次，避免产生重叠批次导致旧批次无法撤销。

    流程：
    1. 创建批次记录（BATCH_PLANNING）
    2. 为每个文件写执行意图（status=planned）
    3. 批次状态改为 BATCH_EXECUTING
    4. 逐项核验 → 创建目录 → 移动 → 更新状态 → 检查取消
    5. 批次状态改为 done/partial/cancelled
    """
    result = ExecuteResult()
    root = os.path.abspath(plan.root)
    # 第二批：双根整理时目标文件夹可能在另一个根（同一磁盘的不同文件夹）。
    # plan.target_root 为空就是旧单根批次，所有路径仍按 root 解析。
    target_root = os.path.abspath(plan_target_base(plan))
    double_root = (os.path.normcase(target_root)
                   != os.path.normcase(root))

    blocked = interrupted_batch_id(storage)
    if blocked is not None:
        result.errors.append(
            f"存在被中断的批次 #{blocked}，请先恢复或撤销该批次后再开始新的整理"
        )
        return result

    unsafe = unsafe_root_reason(root)
    if unsafe:
        result.errors.append(f"已停止整理：{unsafe}")
        return result

    if double_root:
        reason = validate_destination(root, target_root)
        if reason:
            result.errors.append(f"已停止整理：{reason}")
            return result

    selected_items = [i for i in plan.items if i.selected]
    result.batch_id = storage.create_batch(plan, f"待执行 {len(selected_items)} 项")

    # 步骤 2：先持久化所有执行意图
    # S1-02：意图写库失败时立刻中止——批次留在 planning（未完成），
    # 之后会被「核对恢复」流程接手，绝不能在记录不全的情况下继续移动文件。
    # S3 / F-20：整批一次性写入（单次 commit），不再每个动作单独 commit。
    sha_by_index: List[str] = []
    for item in selected_items:
        kind = plan_action_kind(item)
        if kind in (ACTION_PACKAGE, ACTION_KEEP):
            # 文件夹不按文件计算指纹。整包撤销时按路径移回，保护目录不移动。
            sha_by_index.append("")
            continue
        src_path = os.path.join(root, item.file.rel_path)
        sha_by_index.append(item.source_sha256 or sha256_file(src_path) or "")
    try:
        storage.create_actions_bulk(result.batch_id, selected_items, sha_by_index)
    except Exception as e:
        result.errors.append(
            f"写入执行意图失败（共 {len(selected_items)} 项），已中止整理：{e}")
        try:
            storage.update_batch_status(result.batch_id, BATCH_PLANNING)
            storage.conn.commit()
        except Exception:
            pass
        return result
    storage.update_batch_status(result.batch_id, BATCH_EXECUTING)

    # 步骤 3-4：逐项执行
    # S3 / F-20：状态更新按批次缓冲写入（每 _DB_FLUSH_EVERY 项一次 commit），
    # 不再每项一次全表 get_actions + 两次 commit。意图已在移动前落库，
    # 即使缓冲中的结果丢失，中断恢复也能按磁盘状态 + SHA 核对回来。
    created_dirs: set[str] = set()
    pending_updates: List[tuple] = []
    # S1-02：单项写库失败不能让异常穿透整个执行循环——记录下来，
    # 循环结束后把批次明确标成未完成并提交。
    db_write_failed = False

    def _flush(force: bool = False) -> None:
        nonlocal db_write_failed
        if not pending_updates:
            return
        if not force and len(pending_updates) < _DB_FLUSH_EVERY:
            return
        try:
            storage.update_actions_bulk(result.batch_id, pending_updates)
            pending_updates.clear()
        except Exception as e:
            db_write_failed = True
            result.errors.append(f"写入整理记录失败（{len(pending_updates)} 项）：{e}")
            pending_updates.clear()

    def _record(action_idx: int, status: str, error: str = "") -> None:
        pending_updates.append((action_idx, status, error))
        _flush()

    for idx, item in enumerate(selected_items):
        # ---- 取消检查（在每个文件操作前/后）----
        if cancel_event and cancel_event.is_set():
            # 把剩余所有 planned 动作标记为 cancelled
            remaining = selected_items[idx:]
            for remaining_idx, _ in enumerate(remaining):
                real_idx = idx + remaining_idx
                pending_updates.append((real_idx, STATUS_CANCELLED, "用户取消"))
                result.cancelled += 1
            result.was_cancelled = True
            break

        src_path = os.path.join(root, item.file.rel_path)
        target_path = os.path.join(target_root, item.target_rel_path)
        target_dir = os.path.dirname(target_path)

        # ---- 边界校验：目标真实路径必须留在目标根内 ----
        # 单根时目标根就是整理空间；双根时是用户另选的目标文件夹。
        if not _is_within_root(target_path, target_root):
            _record(idx, STATUS_FAILED,
                    error="目标路径越出整理空间（符号链接逃逸）")
            result.failed += 1
            result.errors.append(
                f"失败（目标越出整理空间）：{item.file.rel_path} → "
                f"{item.target_rel_path}")
            continue

        # ---- 边界校验：源真实路径必须留在整理空间内 ----
        # 防止源文件父目录在校验后被换成指向空间外的链接，
        # 导致读到/删掉空间外的文件。
        if not _is_within_root(src_path, root):
            _record(idx, STATUS_FAILED,
                    error="源路径越出整理空间（符号链接逃逸）")
            result.failed += 1
            result.errors.append(
                f"失败（源越出整理空间）：{item.file.rel_path}")
            continue

        kind = plan_action_kind(item)
        if kind == ACTION_KEEP:
            _record(idx, STATUS_SKIPPED, error="手动保护，保持原位，未移动")
            result.skipped += 1
            result.errors.append(
                f"跳过（手动保护，保持原位）：{item.file.rel_path}")
            continue

        package = kind == ACTION_PACKAGE
        danger = affected_reason(src_path, is_dir=package)
        if not danger:
            danger = affected_reason(target_path, is_dir=package)
        if danger:
            _record(idx, STATUS_SKIPPED, error=f"未移动：{danger}")
            result.skipped += 1
            result.errors.append(
                f"跳过（{danger}）：{item.file.rel_path}")
            continue

        if progress_cb:
            progress_cb(idx + 1, len(selected_items), item.file.rel_path)

        if package:
            err, db_failed = _ensure_organize_dirs(
                storage, result.batch_id, target_root, target_dir, created_dirs)
            if db_failed:
                db_write_failed = True
            if err:
                _record(idx, STATUS_FAILED, error=err)
                result.failed += 1
                result.errors.append(
                    f"失败（创建目标目录）：{item.file.rel_path} → "
                    f"{item.target_rel_path}：{err}")
                continue
            if double_root:
                moved_ok, move_err, is_conflict = _move_package_between_roots(
                    src_path, target_path, root, target_root)
            else:
                moved_ok, move_err, is_conflict = _move_package(
                    src_path, target_path, root)
            if not moved_ok:
                if is_conflict:
                    _record(idx, STATUS_SKIPPED, error=f"未移动：{move_err}")
                    result.skipped += 1
                else:
                    _record(idx, STATUS_FAILED, error=f"移动失败：{move_err}")
                    result.failed += 1
                if "没有全部删除" in (move_err or ""):
                    summary = (
                        f"整包没有记为已移动：{item.file.rel_path} → {move_err}")
                else:
                    summary = (
                        f"整包未移动（文件夹仍在原处）："
                        f"{item.file.rel_path} → {move_err}")
                result.errors.append(summary)
                continue
            _record(idx, STATUS_MOVED)
            result.moved += 1
            continue

        # ---- 核验 ----
        if not os.path.isfile(win_long_path(src_path)):
            _record(idx, STATUS_SKIPPED, error="源文件已不存在")
            result.skipped += 1
            result.errors.append(f"跳过（源文件已不存在）：{item.file.rel_path}")
            continue

        stored_sha = sha_by_index[idx]
        current_sha = sha256_file(src_path)
        if current_sha is None:
            # S3 / F-10：读不出来就是"读失败"，不能说成"内容已变化"。
            reason = ("无法读取源文件内容（权限/占用），未移动"
                      if stored_sha else "源文件无法读取，未移动")
            _record(idx, STATUS_SKIPPED, error=reason)
            result.skipped += 1
            result.errors.append(f"跳过（{reason}）：{item.file.rel_path}")
            continue
        if stored_sha and stored_sha != current_sha:
            _record(idx, STATUS_SKIPPED, error="源文件内容已变化")
            result.skipped += 1
            result.errors.append(f"跳过（源文件内容已变化）：{item.file.rel_path}")
            continue

        if os.path.exists(win_long_path(target_path)):
            _record(idx, STATUS_SKIPPED, error="目标路径已被占用")
            result.skipped += 1
            result.errors.append(
                f"跳过（目标路径已被占用）：{item.file.rel_path} → "
                f"{item.target_rel_path}")
            continue

        # 只把本次独占创建成功的目录登记为可清理目录。原来就有的、
        # 以及其他程序抢先创建的，只记成 preexisting，撤销时不删。
        err, db_failed = _ensure_organize_dirs(
            storage, result.batch_id, target_root, target_dir, created_dirs)
        if db_failed:
            db_write_failed = True
        if err:
            _record(idx, STATUS_FAILED, error=err)
            result.failed += 1
            result.errors.append(
                f"失败（创建目标目录）：{item.file.rel_path} → "
                f"{item.target_rel_path}：{err}")
            continue

        # ---- 移动（不覆盖：复制到临时名 → 独占创建目标 → 原子替换 → 删源）----
        # 同卷优先一次「目标存在就失败」的重命名（renamex_np RENAME_EXCL）；
        # 跨卷/不支持时才走复制路径。两条路都不覆盖已存在的目标。
        if double_root:
            moved_ok, move_err, is_conflict = _move_file_between_roots(
                src_path, target_path, root, target_root)
        else:
            moved_ok, move_err, is_conflict = _move_file(
                src_path, target_path, root,
                on_tmp_ready=lambda rel, i=idx: storage.set_action_temp(
                    result.batch_id, i, rel))
        if not moved_ok:
            if is_conflict:
                _record(idx, STATUS_SKIPPED, error=f"未移动：{move_err}")
                result.skipped += 1
            else:
                _record(idx, STATUS_FAILED, error=f"移动失败：{move_err}")
                result.failed += 1
            result.errors.append(
                f"移动失败（保留源文件）：{item.file.rel_path} → {move_err}")
            continue
        storage.set_action_temp(result.batch_id, idx, "")
        _record(idx, STATUS_MOVED)
        result.moved += 1

    _flush(force=True)

    # ---- 批次最终状态 ----
    # S1-02：写库失败过的批次必须标成未完成并提交，
    # 不允许以 done 收尾导致撤销/核对恢复流程被跳过。
    _finalize_batch(storage, result.batch_id, result,
                    force_unfinished=db_write_failed)
    return result


# ======================== 撤销器 ========================

def _action_is_package(action) -> bool:
    """这条历史是不是整包文件夹。

    新记录看 action_kind。规则标识会被分类手册、长期偏好或手动修正改掉，
    不能再用它决定撤销时按文件夹还是按文件处理。
    旧记录没有动作类型，只在规则标识仍是 package 时按文件夹恢复。
    """
    kind = getattr(action, "action_kind", "") or ""
    if kind == "package":
        return True
    if kind == "file":
        return False
    return (getattr(action, "rule_key", "") or "") == "package"


def undo_latest_batch(
    storage: Storage,
    progress_cb: Optional[Callable[[int, int, str], None]] = None,
    cancel_event: Optional[threading.Event] = None,
    only_action_indexes: Optional[set] = None,
) -> UndoResult:
    """撤销最近批次。支持 conflict 状态重试（V0.4）。

    only_action_indexes 有值时只恢复这些条目（按文件撤销）。
    没列进去、且仍然是已移动的文件会留在原地，批次标成部分撤销。
    传空集合不会改成「撤销全部」。

    S1-02/S1-03：撤销不能再报假成功——
    - 批次还在 planning/executing，或仍有 planned/paused 条目时，拒绝撤销
      （这些项的实际状态未确定，需要先「核对恢复」）；
    - 「完整撤销」要求确实恢复了至少 1 项，且没有冲突/错误；
    - 恢复 0 项时不把批次标成 undone，不算完整成功。
    """
    result = UndoResult()
    batch = storage.get_undoable_batch()
    if batch is None:
        result.errors_list.append("没有可撤销的批次")
        return result

    result.batch_id = batch.batch_id
    # S2 F-06：历史库就在当前整理空间内。目录改名/移动后批次里保存的旧
    # root 已经不存在，撤销必须按当前根目录解析文件，不能静默失效。
    root = os.path.abspath(storage.display_root)
    # 第二批：双根批次的文件在另一处目标文件夹；旧批次 target_root 为空。
    target_base = storage.batch_target_base(batch)
    double_root = (os.path.normcase(target_base)
                   != os.path.normcase(root))

    if undo_needs_check(batch):
        result.refused = True
        result.needs_reconciliation = True
        result.errors_list.append(
            "这批撤销记录尚待核对。请在操作历史选中本批，点击「核对恢复」。")
        return result

    # ---- 拒绝条件 1：批次本身状态未确定（还在 planning/executing）----
    if batch.status in (BATCH_PLANNING, BATCH_EXECUTING):
        result.refused = True
        result.errors_list.append(
            f"批次 #{batch.batch_id} 的状态还是「{batch.status}」"
            "（执行过程未确认结束），撤销被拒绝。\n"
            "请先通过「核对恢复」确认每项的真实状态，再决定是否撤销。")
        return result

    actions = storage.get_actions(batch.batch_id)

    # ---- 拒绝条件 2：仍有 planned / paused 条目（单项状态未确定）----
    unfinished = [a for a in actions
                  if a.status in (STATUS_PLANNED, STATUS_PAUSED)]
    if unfinished:
        result.refused = True
        result.errors_list.append(
            f"批次 #{batch.batch_id} 还有 {len(unfinished)} 个状态未确定的条目"
            "（planned/paused），撤销被拒绝：\n"
            "  " + "\n  ".join(a.source_rel for a in unfinished[:10])
            + ("…" if len(unfinished) > 10 else "")
            + "\n请先「核对恢复」或人工处理这些条目，再执行撤销。")
        return result

    target_root_identity = None
    if double_root:
        root_problem = _target_root_blocks_undo(target_base)
        if root_problem:
            result.refused = True
            result.errors_list.append(root_problem)
            return result
        target_root_identity = _real_dir_identity(target_base)
        if target_root_identity is None:
            result.refused = True
            result.errors_list.append("目标文件夹无法确认，已停止撤销。")
            return result

    db_write_failed = False
    recoverables = [a for a in actions if a.status in (STATUS_MOVED, STATUS_CONFLICT)]
    if only_action_indexes is not None:
        result.by_file = True
        wanted = set()
        for raw in only_action_indexes:
            try:
                wanted.add(int(raw))
            except (TypeError, ValueError):
                continue
        if not wanted:
            result.errors_list.append("还没有勾选要撤销的文件。")
            return result
        recoverables = [a for a in recoverables if a.action_index in wanted]
        if not recoverables:
            result.errors_list.append(
                "勾选的记录里没有还能放回原位置的文件。"
                "只能撤销状态为「已移动」或「冲突」的项。")
            return result
    if not recoverables:
        result.errors_list.append("没有需要放回的文件。")
        return result

    try:
        if not storage.begin_undo(batch.batch_id, batch.status):
            result.refused = True
            result.errors_list.append("批次状态已改变，请刷新操作历史后重试。")
            return result
    except Exception as exc:
        result.errors += 1
        result.errors_list.append(f"无法登记撤销，文件没有移动：{exc}")
        return result

    pending_updates: List[tuple] = []
    restored_targets: List[str] = []
    announced_sources: set[str] = set()

    def _flush_undo(force: bool = False) -> None:
        nonlocal db_write_failed
        if not pending_updates:
            return
        if not force and len(pending_updates) < _DB_FLUSH_EVERY:
            return
        try:
            for index, status, _ in pending_updates:
                if status == STATUS_UNDONE:
                    storage.set_action_temp(batch.batch_id, index, "", commit=False)
            storage.update_actions_bulk(batch.batch_id, pending_updates)
            pending_updates.clear()
        except Exception as e:
            db_write_failed = True
            result.errors += 1
            result.errors_list.append(f"写库失败（{len(pending_updates)} 项）：{e}")
            pending_updates.clear()
            try:
                storage.conn.rollback()
            except Exception:
                pass

    def _mark_conflict(action, message: str) -> None:
        pending_updates.append((action.action_index, STATUS_CONFLICT, message))
        result.conflict += 1
        result.conflicts.append(f"{action.source_rel}：{message}")

    for idx, action in enumerate(recoverables):
        if db_write_failed:
            break
        # S3 / guia F-06：撤销可协作取消（当前文件操作完成后停止）
        if cancel_event is not None and cancel_event.is_set():
            result.was_cancelled = True
            result.remaining = len(recoverables) - idx
            result.errors_list.append(
                f"撤销已停止：已恢复 {result.restored} 项，"
                f"剩余 {result.remaining} 项仍在整理目录，可以继续撤销。")
            break
        target_abs = os.path.join(target_base, action.target_rel)
        source_abs = os.path.join(root, action.source_rel)

        if progress_cb:
            progress_cb(idx + 1, len(recoverables), action.source_rel)

        if double_root and _real_dir_identity(target_base) != target_root_identity:
            result.errors += 1
            result.errors_list.append("目标文件夹已发生变化，已停止撤销。")
            break

        # ---- 边界校验：已整理文件的真实路径必须留在它的目标根内 ----
        # 防止 _已整理 等目录在撤销前被换成指向空间外的链接，
        # 导致读到/删掉空间外的文件。
        if not _is_within_root(target_abs, target_base):
            _mark_conflict(
                action, "目标路径越出整理空间（符号链接逃逸），无法恢复")
            _flush_undo()
            continue

        if _action_is_package(action):
            if os.path.islink(target_abs) or not os.path.isdir(win_long_path(target_abs)):
                _mark_conflict(action, "目标文件夹已消失，无法恢复（需人工核对）")
                _flush_undo()
                continue
            if os.path.lexists(win_long_path(source_abs)):
                _mark_conflict(action, "原路径已被占用，不能恢复")
                _flush_undo()
                continue
            problem = _restore_source_parents(
                root, source_abs, result, announced_sources)
            if problem:
                pending_updates.append(
                    (action.action_index, STATUS_CONFLICT,
                     f"恢复失败（创建父目录）：{problem}"))
                result.errors += 1
                result.errors_list.append(
                    f"恢复失败：{action.source_rel} ← 创建父目录：{problem}")
                _flush_undo()
                continue
            if double_root:
                moved_ok, move_err, is_conflict = _move_package_between_roots(
                    target_abs, source_abs, target_base, root)
            else:
                moved_ok, move_err, is_conflict = _move_package(
                    target_abs, source_abs, root)
            if not moved_ok:
                pending_updates.append(
                    (action.action_index, STATUS_CONFLICT,
                     f"恢复失败：{move_err}"))
                if is_conflict:
                    result.conflict += 1
                    result.conflicts.append(f"{action.source_rel}：{move_err}")
                else:
                    result.errors += 1
                result.errors_list.append(
                    f"恢复失败：{action.source_rel} ← {move_err}")
                _flush_undo()
                continue
            pending_updates.append(
                (action.action_index, STATUS_UNDONE, "整包文件夹已移回原处"))
            result.restored += 1
            restored_targets.append(action.target_rel)
            _flush_undo()
            continue

        if not os.path.isfile(win_long_path(target_abs)):
            _mark_conflict(action, "目标文件已消失，无法恢复（需人工核对）")
            _flush_undo()
            continue

        # S3 / F-10/F-11：读失败 ≠ 内容被修改。没有记录指纹时按路径恢复，
        # 但把情况写进说明，绝不谎报"内容已被修改"。
        nd_note = ""
        if not action.source_sha256:
            nd_note = "原记录没有内容指纹，按路径恢复"
        current_sha = sha256_file(target_abs)
        if current_sha is None:
            _mark_conflict(
                action, "目标文件无法读取（权限/占用），不能核对内容；"
                        "请关闭占用它的程序后重试，或确认后标记已人工处理")
            _flush_undo()
            continue
        if action.source_sha256 and current_sha != action.source_sha256:
            _mark_conflict(action, "目标内容已变化（与记录的内容指纹不一致）")
            _flush_undo()
            continue

        if os.path.exists(win_long_path(source_abs)):
            _mark_conflict(action, "原路径已被占用，不能恢复")
            _flush_undo()
            continue

        problem = _restore_source_parents(
            root, source_abs, result, announced_sources)
        if problem:
            pending_updates.append(
                (action.action_index, STATUS_CONFLICT,
                 f"恢复失败（创建父目录）：{problem}"))
            result.errors += 1
            result.errors_list.append(
                f"恢复失败：{action.source_rel} ← 创建父目录：{problem}")
            _flush_undo()
            continue

        # 不覆盖的落盘：与执行器同一套。原路径已被占用时返回冲突，
        # 绝不覆盖原路径上新出现的文件。
        if double_root:
            moved_ok, move_err, is_conflict = _move_file_between_roots(
                target_abs, source_abs, target_base, root)
        else:
            moved_ok, move_err, is_conflict = _move_file(
                target_abs, source_abs, root,
                on_tmp_ready=lambda rel, i=action.action_index: storage.set_action_temp(
                    batch.batch_id, i, rel))
        if not moved_ok:
            pending_updates.append(
                (action.action_index, STATUS_CONFLICT,
                 f"恢复失败：{move_err}"))
            if is_conflict:
                result.conflict += 1
                result.conflicts.append(
                    f"{action.source_rel}：{move_err}")
            else:
                result.errors += 1
            result.errors_list.append(
                f"恢复失败：{action.source_rel} ← {move_err}")
            _flush_undo()
            continue
        pending_updates.append(
            (action.action_index, STATUS_UNDONE, nd_note))
        result.restored += 1
        restored_targets.append(action.target_rel)
        if nd_note:
            result.notes.append(f"{action.source_rel}：{nd_note}")
        _flush_undo()

    _flush_undo(force=True)
    if not db_write_failed:
        try:
            if result.was_cancelled:
                final_status = (BATCH_PARTIAL_UNDONE if result.restored else batch.status)
            elif result.conflict or result.errors:
                final_status = BATCH_PARTIAL_FAILED_UNDONE
            else:
                result.remaining = sum(
                    a.status in (STATUS_MOVED, STATUS_CONFLICT)
                    for a in storage.get_actions(batch.batch_id))
                final_status = BATCH_PARTIAL_UNDONE if result.remaining else BATCH_UNDONE
            scope = "按文件撤销" if result.by_file else "撤销"
            storage.commit_batch_outcome(
                batch.batch_id, final_status,
                f"{scope} 恢复 {result.restored} / 冲突 {result.conflict} / 错误 {result.errors}",
                finished_at=(not result.was_cancelled and _batch_is_finished(final_status)),
            )
        except Exception as exc:
            db_write_failed = True
            result.errors += 1
            result.errors_list.append(f"撤销状态和摘要没能写上：{exc}")

    if db_write_failed:
        result.needs_reconciliation = True
        result.errors_list.append(
            "撤销记录没能保存完整。请在操作历史选择「核对恢复」，确认文件位置。")
    else:
        try:
            _note_retained_dirs(storage, batch.batch_id, target_base,
                                restored_targets, result.notes)
        except (OSError, sqlite3.DatabaseError):
            result.notes.append("暂时无法读取目录记录，空目录已保留。")

    return result


def undo_selected_actions(
    storage: Storage,
    action_indexes,
    progress_cb: Optional[Callable[[int, int, str], None]] = None,
    cancel_event: Optional[threading.Event] = None,
) -> UndoResult:
    """只把最近一批里勾选的文件放回原位置。其余已移动文件保持现状。"""
    return undo_latest_batch(
        storage,
        progress_cb=progress_cb,
        cancel_event=cancel_event,
        only_action_indexes=set(action_indexes or []),
    )


def undo_needs_check(batch: Optional[BatchRecord]) -> bool:
    status = getattr(batch, "status", "")
    if status == BATCH_UNDO_NEEDS_CHECK:
        return True
    # 兼容旧版本已经放回全部文件，却没能将批次标为已撤销的记录。
    actions = getattr(batch, "actions", ())
    return (status == BATCH_PARTIAL_FAILED_UNDONE
            and any(a.status == STATUS_UNDONE for a in actions)
            and all(a.status in (STATUS_UNDONE, STATUS_FAILED, STATUS_SKIPPED,
                                 STATUS_CANCELLED) for a in actions))


def _undo_disk_state(root: str, target_base: str, action: ActionRecord) -> str:
    """只以可信路径上实际存在的文件内容和另一端确实缺失为证据。"""
    paths = []
    for base, rel in ((root, action.source_rel), (target_base, action.target_rel)):
        if (not rel or os.path.isabs(rel) or os.path.splitdrive(rel)[0]
                or ".." in rel.split(os.sep)):
            return "unclear"
        path = os.path.join(base, rel)
        if (_hop_untrusted(base, path) or not _is_within_root(path, base)
                or not os.path.isdir(win_long_path(base))):
            return "unclear"
        paths.append(path)

    def snapshot(path: str) -> str:
        try:
            st = os.lstat(win_long_path(path))
        except FileNotFoundError:
            return "absent"
        except OSError:
            return "unknown"
        if _action_is_package(action):
            # 整包没有内容摘要。只有此前已提交的撤销状态可参与确认。
            if action.status == STATUS_UNDONE and stat.S_ISDIR(st.st_mode):
                return "recorded_directory"
            return "unknown"
        if (stat.S_ISREG(st.st_mode) and action.source_sha256
                and sha256_file(path) == action.source_sha256):
            return "same_file"
        return "unknown"

    src, tgt = map(snapshot, paths)
    if src in ("same_file", "recorded_directory") and tgt == "absent":
        return "restored"
    if tgt == "same_file" and src == "absent":
        return "organized"
    return "unclear"


def _reconcile_incomplete_undo(storage: Storage, batch: BatchRecord, root: str,
                               target_base: str, result: RecoverResult,
                               progress_cb: Optional[Callable[[int, int, str], None]],
                               cancel_event: Optional[threading.Event]) -> None:
    """确认上次撤销的落点，只修补历史。情况不明时保留待核对状态。"""
    result.batch_status_after = batch.status

    def finish(message: str) -> None:
        result.undo_check_message = message
        result.report.append(message)

    roots = tuple(dict.fromkeys((root, target_base)))
    root_id = [_real_dir_identity(path) for path in roots]
    if any(i is None for i in root_id):
        finish("来源或目标文件夹无法确认。请接回原位置后重新核对。")
        return
    if any(a.status in (STATUS_PLANNED, STATUS_PAUSED) for a in batch.actions):
        finish("批次仍有状态不明确的整理项目，请先人工核对这些文件。")
        return
    relevant = [a for a in batch.actions
                if a.status in (STATUS_MOVED, STATUS_CONFLICT, STATUS_UNDONE)]
    if not relevant:
        finish("当前记录缺少足够的撤销信息，请对照历史和磁盘位置。")
        return

    classified = []
    for index, action in enumerate(relevant, 1):
        if cancel_event is not None and cancel_event.is_set():
            finish("已停止核对，批次记录保持原状。")
            return
        if progress_cb:
            progress_cb(index, len(relevant), action.source_rel)
        state = _undo_disk_state(root, target_base, action)
        classified.append((action, state))
    if cancel_event is not None and cancel_event.is_set():
        finish("已停止核对，批次记录保持原状。")
        return
    if root_id != [_real_dir_identity(path) for path in roots]:
        finish("核对时来源或目标文件夹已发生变化，请重新核对。")
        return

    unclear = [a.source_rel for a, state in classified if state == "unclear"]
    if unclear:
        result.paused = len(unclear)
        finish("这些项目无法确认位置或内容，核对后可以重试：\n"
               + "\n".join(unclear[:10]))
        return
    organized = [a for a, state in classified if state == "organized"]
    final_status = BATCH_PARTIAL_UNDONE if organized else BATCH_UNDONE
    summary = ("还有文件留在整理后的位置，可以继续撤销。" if organized
               else "文件已在原位置，撤销记录已核对。")
    try:
        for action, state in classified:
            status = STATUS_UNDONE if state == "restored" else STATUS_MOVED
            if status == STATUS_UNDONE and action.temp_rel:
                storage.set_action_temp(batch.batch_id, action.action_index, "", commit=False)
            if action.status != status:
                storage.update_action(
                    batch.batch_id, action.action_index, status,
                    error="按磁盘内容核对后补记", commit=False)
        storage.commit_batch_outcome(
            batch.batch_id, final_status, summary,
            finished_at=_batch_is_finished(final_status))
    except Exception as exc:
        storage.conn.rollback()
        finish(f"核对结果未能保存，可稍后重试：{exc}")
        return
    result.batch_status_after = final_status
    finish(summary)


# ======================== 中断恢复 ========================

def recover_batch(storage: Storage, batch_id: Optional[int] = None,
                  progress_cb: Optional[Callable[[int, int, str], None]] = None,
                  cancel_event: Optional[threading.Event] = None) -> RecoverResult:
    """
    核对未完成批次的磁盘实际状态，决定每个 planned 动作的真实情况。

    V1.2 第二轮：可选 progress_cb(checked, total, current_path)——
    后台核对恢复线程用它汇报进度（按“待核对动作数”统计口径），
    原有不传回调的调用方式完全兼容。

    核心核对（每个 status=planned 的动作）：
      A) src exists + target not exists
         → 动作还没执行，保持 planned（下次启动会继续）

      B) src not exists + target exists + sha(target) == source_sha256
         → 移动成功但状态没写进去（进程在 os.rename 后、update_action 前被杀）
         → 补记为 moved

      C) src not exists + target exists + sha(target) != source_sha256
         → 磁盘变化不可信，暂停人工处理

      D) src not exists + target not exists
         → 什么情况都有可能（被其他程序删了、移动了之后又被移走、……）
         → 暂停人工处理

      E) src exists + target exists
         → 磁盘状态和 planned 预期不符（target 不该存在）
         → 暂停人工处理

      F) src exists + target exists + sha(target) == source_sha256
         → 可能是跨文件系统场景先 copy 成功，os.rename 失败 → 已复制，
           但原文件还在（没删干净）。这种情况直接补记 moved 会导致
           两个副本存在。标记 skipped 可能更安全——两个文件都保留。
         → 实际更保守：paused

    对 status=cancelled 的 planned 动作：同样核对，发现已移动则补记 moved。
    """
    result = RecoverResult()

    # 找到批次
    if batch_id is None:
        # 找最近一个执行中/部分完成的批次
        cur = storage.conn.execute(
            "SELECT id FROM batches WHERE status IN (?, ?, ?, ?, ?, ?) "
            "ORDER BY id DESC LIMIT 1",
            (BATCH_PLANNING, BATCH_EXECUTING,
             BATCH_PARTIAL, BATCH_CANCELLED, BATCH_RECOVERED_PARTIAL,
             BATCH_UNDO_NEEDS_CHECK),
        )
        row = cur.fetchone()
        if not row:
            cur = storage.conn.execute(
                "SELECT id FROM batches ORDER BY id DESC LIMIT 1")
            row = cur.fetchone()
            if not row:
                result.report.append("没有任何批次记录")
                return result
        batch_id = row[0]

    batch = storage.get_batch(batch_id)
    if batch is None:
        result.report.append(f"批次 #{batch_id} 不存在")
        return result

    result.batch_id = batch_id
    # 目录改名/移动后，按当前根目录核对文件（批次里的旧 root 仅作记录）；
    # 双根批次的目标文件按批次记录的目标文件夹核对。
    root = os.path.abspath(storage.display_root)
    target_base = storage.batch_target_base(batch)
    if undo_needs_check(batch):
        _reconcile_incomplete_undo(storage, batch, root, target_base, result,
                                   progress_cb, cancel_event)
        return result
    if batch.status in (BATCH_UNDONE, BATCH_PARTIAL_UNDONE, BATCH_PARTIAL_FAILED_UNDONE):
        result.batch_status_after = batch.status
        return result

    # 只处理 status ∈ {planned, cancelled} 的动作
    # 进度统计口径：待核对（planned/cancelled）动作数
    all_actions = storage.get_actions(batch_id)
    to_check = [a for a in all_actions
                if a.status in (STATUS_PLANNED, STATUS_CANCELLED)]
    total_to_check = len(to_check)
    checked = 0

    for action in to_check:
        # S3 / guia F-06：核对恢复可协作取消
        if cancel_event is not None and cancel_event.is_set():
            result.report.append("核对已取消（未处理的项目保持原状态）")
            break
        if progress_cb is not None:
            try:
                progress_cb(checked, total_to_check,
                            os.path.join(root, action.source_rel))
            except Exception:
                pass   # 进度回调异常不影响核对本身
        checked += 1

        src_abs = os.path.join(root, action.source_rel)
        tgt_abs = os.path.join(target_base, action.target_rel)

        if _action_is_package(action):
            src_dir = os.path.isdir(win_long_path(src_abs)) and not os.path.islink(src_abs)
            tgt_dir = os.path.isdir(win_long_path(tgt_abs)) and not os.path.islink(tgt_abs)
            if src_dir and not tgt_dir:
                result.still_planned += 1
            elif not src_dir and tgt_dir:
                storage.update_action(
                    batch_id, action.action_index, STATUS_MOVED,
                    error="[恢复补记] 整包文件夹已在目标位置")
                result.recovered_moved += 1
            else:
                storage.update_action(
                    batch_id, action.action_index, STATUS_PAUSED,
                    error="[恢复] 整包文件夹的原位置和目标位置无法核对，需人工确认")
                result.paused += 1
            continue

        src_exists = os.path.isfile(win_long_path(src_abs))
        tgt_exists = os.path.isfile(win_long_path(tgt_abs))
        tgt_sha = sha256_file(tgt_abs) if tgt_exists else None
        tgt_sha_matches = (tgt_sha == action.source_sha256) and (action.source_sha256 != "")
        # S3 / F-10：旧记录没有内容指纹时，用大小做保守核对（并在说明里标注）
        size_matches = False
        if tgt_exists and not action.source_sha256:
            try:
                size_matches = (os.path.getsize(win_long_path(tgt_abs))
                                == int(action.source_size or 0))
            except OSError:
                size_matches = False
        can_confirm_moved = tgt_sha_matches or (
            tgt_exists and not action.source_sha256 and size_matches)

        case_desc = ""

        if src_exists and not tgt_exists:
            # 情况 A：还没执行 → 保持 planned
            case_desc = f"A:src在+target不在 → 保持{action.status}"
            result.still_planned += 1
            # 不改 action 的 status

        elif not src_exists and tgt_exists and can_confirm_moved:
            # 情况 B：移动成功但状态没写 → 补记 moved
            if tgt_sha_matches:
                case_desc = "B:src消失+target在+sha匹配 → 补记moved"
                note = "[恢复补记] 进程中断后核对"
            else:
                case_desc = "B:src消失+target在+大小一致（无指纹）→ 补记moved"
                note = "[恢复补记] 进程中断后核对（原记录无内容指纹，仅按大小核对）"
            storage.update_action(batch_id, action.action_index, STATUS_MOVED,
                                  error=note)
            result.recovered_moved += 1

        elif not src_exists and tgt_exists and tgt_sha is None:
            # 目标存在但读不出来：不能说成"内容不符"
            case_desc = "C:src消失+target无法读取 → paused"
            storage.update_action(
                batch_id, action.action_index, STATUS_PAUSED,
                error="[恢复] 目标文件无法读取（权限/占用），需人工确认")
            result.paused += 1

        elif not src_exists and tgt_exists and not can_confirm_moved:
            # 情况 C
            case_desc = "C:src消失+target在+内容不符 → paused"
            storage.update_action(batch_id, action.action_index, STATUS_PAUSED,
                                  error=f"[恢复] target SHA={tgt_sha[:10] if tgt_sha else 'none'} ≠ 预期")
            result.paused += 1

        elif not src_exists and not tgt_exists:
            # 情况 D
            case_desc = f"D:src消失+target消失 → paused"
            storage.update_action(batch_id, action.action_index, STATUS_PAUSED,
                                  error="[恢复] src 和 target 都不存在")
            result.paused += 1

        elif src_exists and tgt_exists:
            # 情况 E：src 在、target 也在
            # 如果 target SHA 匹配，可能是 copy+del 没删干净。保守标记 paused。
            if tgt_sha_matches:
                case_desc = f"F:src在+target在+sha匹配 → paused (可能 copy 未删干净)"
                storage.update_action(batch_id, action.action_index, STATUS_PAUSED,
                                      error="[恢复] src 和 target 同时存在，可能跨盘 copy 未删")
            else:
                case_desc = f"E:src在+target在+sha不匹配 → paused"
                storage.update_action(batch_id, action.action_index, STATUS_PAUSED,
                                      error="[恢复] src 和 target 同时存在且 target 内容不符")
            result.paused += 1

        else:
            case_desc = f"???:无法分类"
            storage.update_action(batch_id, action.action_index, STATUS_PAUSED,
                                  error="[恢复] 无法分类的磁盘状态")
            result.paused += 1

        line = f"  [{action.status}] {action.source_rel} → {action.target_rel} | {case_desc}"
        result.report.append(line)

    # 更新批次最终状态
    actions_now = storage.get_actions(batch_id)
    moved = sum(1 for a in actions_now if a.status == STATUS_MOVED)
    failed = sum(1 for a in actions_now if a.status == STATUS_FAILED)
    skipped = sum(1 for a in actions_now if a.status == STATUS_SKIPPED)
    cancelled = sum(1 for a in actions_now if a.status == STATUS_CANCELLED)
    paused = sum(1 for a in actions_now if a.status == STATUS_PAUSED)
    planned_still = sum(1 for a in actions_now if a.status == STATUS_PLANNED)

    if paused > 0:
        final_status = BATCH_RECOVERED_PARTIAL
    elif planned_still > 0 and moved > 0:
        # 有已移动的，也有还没执行的 —— 恢复后状态不完整
        final_status = BATCH_RECOVERED_PARTIAL
    elif planned_still > 0 and moved == 0:
        # 全是 planned —— 从未真正执行过
        final_status = BATCH_CANCELLED_CLEAN
    elif moved > 0:
        final_status = BATCH_PARTIAL if (failed or skipped or cancelled) else BATCH_DONE
    elif cancelled > 0 and moved == 0:
        final_status = BATCH_CANCELLED_CLEAN
    elif cancelled > 0:
        final_status = BATCH_CANCELLED
    elif failed or skipped:
        final_status = BATCH_PARTIAL
    else:
        final_status = BATCH_CANCELLED_CLEAN

    # 仍有 planned/paused 的批次没有结束，不写 finished_at，避免和后续执行交错
    storage.update_batch_status(
        batch_id, final_status, finished_at=_batch_is_finished(final_status))
    result.batch_status_after = final_status

    storage.conn.execute(
        "UPDATE batches SET summary = ? WHERE id = ?",
        (f"[恢复] moved={moved} failed={failed} skipped={skipped} "
         f"cancelled={cancelled} paused={paused}",
         batch_id),
    )
    storage.conn.commit()

    return result


# ======================== 辅助 ========================

def _is_within_root(path: str, root: str) -> bool:
    """解析符号链接后，path 的真实路径是否仍在 root 的真实路径之内。

    用于拦截「_已整理 等目录是指向空间外的符号链接」导致文件/目录逃逸。
    用户选定的整理空间本身若是符号链接，以 realpath(root) 为基准，
    因此仍允许在该空间内整理；只拦截从空间内部逃到空间外的路径。
    """
    real_root = os.path.realpath(root)
    real_path = os.path.realpath(path)
    root_key = os.path.normcase(real_root)
    path_key = os.path.normcase(real_path)
    return path_key == root_key or path_key.startswith(root_key + os.sep)


@dataclass
class _DirClaim:
    """一次准备目录时看到的真实目录。purpose 决定撤销时能不能清理。"""
    rel_path: str
    abs_path: str
    dev: int
    ino: int
    birth_ns: Optional[int]
    volume_id: str
    purpose: str


def _birth_ns(st) -> Optional[int]:
    """目录创建时间。Unix 用 birthtime；Windows 的 st_ctime 才是创建时间。

    不能在 Unix 上用 st_ctime：那是元数据变更时间，放进一个文件就会变，
    会把仍是原目录误判成「已经不是当初那个」。
    """
    if os.name == "nt":
        value = getattr(st, "st_ctime_ns", None)
        if value is None:
            return None
        try:
            return int(value)
        except (TypeError, ValueError):
            return None
    if hasattr(st, "st_birthtime_ns"):
        try:
            return int(st.st_birthtime_ns)
        except (TypeError, ValueError):
            pass
    birth = getattr(st, "st_birthtime", None)
    if birth is None:
        return None
    try:
        return int(float(birth) * 1_000_000_000)
    except (TypeError, ValueError):
        return None


def _volume_id_of(path: str) -> str:
    try:
        dev = int(os.stat(win_long_path(path)).st_dev)
    except OSError:
        return ""
    cached = _VOLUME_ID_BY_DEV.get(dev)
    if cached:
        return cached
    try:
        info = probe_volume(path)
    except Exception:
        return ""
    value = info.volume_id if info else ""
    if value:
        _VOLUME_ID_BY_DEV[dev] = value
    return value


def _lexical_rel(root: str, path: str) -> Optional[str]:
    """path 相对 root 的词法路径。逃出 root 时返回 None。空串表示就是 root。"""
    try:
        rel = os.path.relpath(os.path.abspath(path), os.path.abspath(root))
    except ValueError:
        return None
    if rel == ".":
        return ""
    if rel.startswith("..") or os.path.isabs(rel):
        return None
    if ".." in rel.split(os.sep):
        return None
    return rel


def _child_paths(root: str, directory: str) -> List[str]:
    """root 之下、直到 directory 的每一级（不含 root 自己）。"""
    rel = _lexical_rel(root, directory)
    if rel is None:
        raise OSError(f"目标目录越出整理空间：{directory}")
    if rel == "":
        return []
    if not _is_within_root(directory, root):
        raise OSError(f"目标目录越出整理空间（符号链接逃逸）：{directory}")
    cur = os.path.abspath(root)
    paths = []
    for part in rel.split(os.sep):
        cur = os.path.join(cur, part)
        paths.append(cur)
    return paths


def _real_dir_identity(path: str):
    """真实目录的 (dev, ino, birth_ns)。链接、联接和其他重解析点返回 None。"""
    if _is_link_like(path):
        return None
    try:
        st = os.lstat(win_long_path(path))
    except OSError:
        return None
    if getattr(st, "st_reparse_tag", 0) or not stat.S_ISDIR(st.st_mode):
        return None
    if not st.st_ino:
        return None
    return int(st.st_dev), int(st.st_ino), _birth_ns(st)


def _hop_untrusted(root: str, path: str) -> bool:
    """root 以下任一已存在的路径成分是符号链接、联接或其他重解析点。"""
    rel = _lexical_rel(root, path)
    if rel is None:
        return True
    if rel == "":
        return False
    cur = os.path.abspath(root)
    for part in rel.split(os.sep):
        cur = os.path.join(cur, part)
        try:
            exists = os.path.lexists(win_long_path(cur))
        except OSError:
            return True
        if not exists:
            return False
        if _is_link_like(cur):
            return True
    return False


def _retained_dir_reason(path: str, dev: Optional[int], ino: Optional[int],
                    birth_ns: Optional[int]) -> str:
    """判断这个空目录能不能删。当前系统上不调用 rmdir。

    返回 unbound / changed / missing / link / nonempty / failed。
    身份读不到，或路径已经换成另一个同名目录时，直接留下。
    按路径删除和最后一次身份核对是两次操作，换目录、换祖先或
    另一份历史库共用同一个目标时，没法保证删到的就是刚才那个目录。
    没有能把删除绑到这个 inode 的能力时，返回 unbound，由调用方保留。
    """
    if dev is None or ino in (None, 0):
        return "missing"
    if _is_link_like(path):
        return "link"

    def _matches(ident) -> str:
        if ident is None:
            return "missing"
        live_dev, live_ino, live_birth = ident
        if int(live_dev) != int(dev) or int(live_ino) != int(ino):
            return "changed"
        if (birth_ns is not None and live_birth is not None
                and int(live_birth) != int(birth_ns)):
            return "changed"
        return "ok"

    state = _matches(_real_dir_identity(path))
    if state != "ok":
        return state
    try:
        if os.listdir(win_long_path(path)):
            return "nonempty"
    except OSError:
        return "failed"
    state = _matches(_real_dir_identity(path))
    if state != "ok":
        return state
    return "unbound"


def _target_root_blocks_undo(path: str) -> str:
    """双根目标根缺失、变成链接或身份读不到时，返回停止原因。空串表示可以继续。"""
    if not path or not os.path.lexists(win_long_path(path)):
        return "目标文件夹现在不在了，已停止这次撤销，没有移动文件。"
    if _is_link_like(path):
        return ("目标文件夹现在是链接或联接，已停止这次撤销，"
                "没有顺着链接移动文件。")
    if _real_dir_identity(path) is None:
        return "目标文件夹的身份现在确认不了，已停止这次撤销，没有移动文件。"
    return ""


def _prepare_dirs(root: str, directory: str) -> tuple[list[_DirClaim], list[_DirClaim]]:
    """逐级准备目录。返回 (本次独占创建的, 原来就有或被别人抢先创建的)。

    用 mkdir 而不是 makedirs(exist_ok=True)：别人先创建成功时这里收到
    FileExistsError，不能把那个目录记成自己的。失败时保留目录。
    """
    paths = _child_paths(root, directory)
    volume_id = _volume_id_of(root)
    root_abs = os.path.abspath(root)
    created: list[_DirClaim] = []
    preexisting: list[_DirClaim] = []
    try:
        for path in paths:
            rel = os.path.relpath(path, root_abs)
            if _is_link_like(path):
                raise OSError(f"路径经过链接或联接，没有继续创建：{path}")
            ident = _real_dir_identity(path)
            if ident is not None:
                dev, ino, birth = ident
                preexisting.append(_DirClaim(
                    rel, path, dev, ino, birth, volume_id, "preexisting"))
                continue
            if os.path.lexists(win_long_path(path)):
                raise OSError(f"目标位置已有同名文件或链接，不能当作文件夹：{path}")
            try:
                os.mkdir(win_long_path(path))
            except FileExistsError:
                ident = _real_dir_identity(path)
                if ident is None:
                    raise OSError(
                        f"目标位置已有同名文件或链接，不能当作文件夹：{path}")
                dev, ino, birth = ident
                preexisting.append(_DirClaim(
                    rel, path, dev, ino, birth, volume_id, "preexisting"))
                continue
            ident = _real_dir_identity(path)
            if ident is None:
                # 身份确认不了就不能删。目录留在原地，文件也不会移进去。
                raise OSError(
                    f"新建的文件夹无法确认身份：{path}。"
                    "删除没法准确对应到这个文件夹，所以先保留。")
            dev, ino, birth = ident
            created.append(_DirClaim(
                rel, path, dev, ino, birth, volume_id, "organize"))
    except Exception as exc:
        kept = [claim.rel_path for claim in created]
        if kept:
            raise OSError(
                f"{exc}。刚建的空文件夹已保留"
                "（删除没法准确对应到这个文件夹）："
                + "、".join(kept)
            ) from exc
        raise
    return created, preexisting


def _ensure_organize_dirs(storage, batch_id: int, root: str, directory: str,
                          seen: set) -> tuple[Optional[str], bool]:
    """把目录准备好并写入归属。返回 (错误说明, 是否写库失败)。

    写库失败时保留本次新建的空目录，不继续移动本项文件。
    """
    try:
        created, preexisting = _prepare_dirs(root, directory)
    except OSError as exc:
        return f"创建目录失败：{exc}", False
    try:
        for claim in preexisting + created:
            if claim.rel_path in seen:
                continue
            storage.record_created_dir(
                batch_id, claim.rel_path,
                dev=claim.dev, ino=claim.ino, birth_ns=claim.birth_ns,
                volume_id=claim.volume_id, purpose=claim.purpose)
            seen.add(claim.rel_path)
    except Exception:
        storage.conn.rollback()
        detail = "数据库记录异常，需要进一步核对"
        if created:
            detail += "。新建的文件夹已保留"
        return detail, True
    return None, False


def _ensure_restore_dirs(root: str, directory: str) -> List[str]:
    """为撤销重建来源父目录。返回实际新建的相对路径，不登记为整理目录。"""
    paths = _child_paths(root, directory)
    root_abs = os.path.abspath(root)
    made: List[str] = []
    for path in paths:
        if _is_link_like(path):
            raise OSError(f"原位置经过链接或联接，没有重建文件夹：{path}")
        if _real_dir_identity(path) is not None:
            continue
        if os.path.lexists(win_long_path(path)):
            raise OSError(f"原位置已有同名文件或链接，不能重建文件夹：{path}")
        try:
            os.mkdir(win_long_path(path))
        except FileExistsError:
            if _real_dir_identity(path) is None:
                raise OSError(f"原位置已有同名文件或链接，不能重建文件夹：{path}")
            continue
        made.append(os.path.relpath(path, root_abs))
    return made


def _restore_source_parents(root: str, source_abs: str, result,
                            announced: set) -> Optional[str]:
    """重建来源父目录。成功时把说明写入 notes，失败时返回原因。"""
    source_dir = os.path.dirname(source_abs)
    if not source_dir:
        return None
    try:
        made = _ensure_restore_dirs(root, source_dir)
    except OSError as exc:
        return str(exc)
    for rel in made:
        if rel in announced:
            continue
        announced.add(rel)
        result.notes.append(
            f"原来的文件夹「{rel}」已经不在，已重新建立，用来放回文件。")
    return None


def _rel_key(rel: str) -> str:
    text = os.path.normpath(str(rel or "").replace("\\", os.sep))
    if text in (".", ""):
        return ""
    return os.path.normcase(text)


def _ancestor_keys(target_rel: str) -> set[str]:
    keys: set[str] = set()
    parent = os.path.dirname(target_rel)
    while True:
        key = _rel_key(parent)
        if not key:
            break
        keys.add(key)
        nxt = os.path.dirname(parent)
        if nxt == parent:
            break
        parent = nxt
    return keys


def _abs_under_root(root: str, rel: str) -> Optional[str]:
    if os.path.isabs(rel):
        return None
    key = _rel_key(rel)
    organizer = _rel_key(".organizer")
    if (not key or key == organizer
            or key.startswith(organizer + os.sep)):
        return None
    root_abs = os.path.abspath(root)
    abs_dir = os.path.abspath(os.path.join(root_abs, rel))
    if _lexical_rel(root_abs, abs_dir) is None:
        return None
    if os.path.normcase(abs_dir) == os.path.normcase(root_abs):
        return None
    return abs_dir


def _same_or_under(parent_abs: str, child_abs: str) -> bool:
    parent = os.path.normcase(os.path.abspath(parent_abs))
    child = os.path.normcase(os.path.abspath(child_abs))
    return child == parent or child.startswith(parent + os.sep)


def _dir_still_needed(storage, abs_dir: str) -> bool:
    """还有已移动、冲突、计划中或暂停的文件落在这个目录里。

    只查询当前这份 history.db。两个来源各自一份历史库、又整理到同一个
    目标时，这里看不到另一份库里的未完成动作。那种共用超出已验证范围：
    目录里还有文件时会因为非空而留下；不能据此认为跨库占用也已被核对。
    """
    rows = storage.conn.execute(
        "SELECT a.target_rel, b.target_root FROM actions a "
        "JOIN batches b ON b.id = a.batch_id "
        "WHERE a.status IN (?, ?, ?, ?)",
        (STATUS_MOVED, STATUS_CONFLICT, STATUS_PLANNED, STATUS_PAUSED),
    ).fetchall()
    for target_rel, target_root in rows:
        base = (os.path.abspath(target_root) if target_root
                else os.path.abspath(storage.display_root))
        target_abs = os.path.abspath(os.path.join(base, target_rel))
        # 文件看父目录；整包的目标本身就是目录，不能只看它的上一级。
        if (_same_or_under(abs_dir, target_abs)
                or _same_or_under(abs_dir, os.path.dirname(target_abs))):
            return True
    return False


def _other_batch_owns_inode(storage, batch_id: int, dev: int, ino: int) -> bool:
    rows = storage.conn.execute(
        "SELECT c.dev, c.ino, c.purpose, b.status FROM created_dirs c "
        "JOIN batches b ON b.id = c.batch_id WHERE c.batch_id != ?",
        (batch_id,),
    ).fetchall()
    for other_dev, other_ino, purpose, status in rows:
        if status == BATCH_UNDONE or (purpose or "") != "organize":
            continue
        try:
            if other_dev is None or other_ino in (None, ""):
                continue
            if int(other_dev) == int(dev) and int(other_ino) == int(ino):
                return True
        except (TypeError, ValueError):
            continue
    return False


def _identity_state(path: str, record: CreatedDirRecord, volume_id: str) -> str:
    """ok / missing / changed / link / absent。"""
    if not record.has_identity:
        return "missing"
    if _is_link_like(path):
        return "link"
    try:
        st = os.lstat(win_long_path(path))
    except FileNotFoundError:
        return "absent"
    except OSError:
        return "changed"
    if getattr(st, "st_reparse_tag", 0) or not stat.S_ISDIR(st.st_mode):
        return "link" if _is_link_like(path) else "changed"
    if int(st.st_dev) != int(record.dev) or int(st.st_ino) != int(record.ino):
        return "changed"
    birth = _birth_ns(st)
    if (record.birth_ns is not None and birth is not None
            and int(birth) != int(record.birth_ns)):
        return "changed"
    if record.volume_id and volume_id and record.volume_id != volume_id:
        return "changed"
    return "ok"


def _note_retained_dirs(storage: Storage, batch_id: int, root: str,
                        restored_rels: List[str], notes: List[str]) -> None:
    """说明已还原文件的目标目录为何保留。此处不删除目录。"""
    relevant: set[str] = set()
    for rel in restored_rels:
        relevant.update(_ancestor_keys(rel))
    if not relevant:
        return
    records = storage.get_created_dir_records(batch_id)
    volume_id = _volume_id_of(root)
    root_abs = os.path.abspath(root)
    kept_notes: list[str] = []

    def depth(rec: CreatedDirRecord) -> int:
        return os.path.normpath(rec.rel_path).count(os.sep)

    for rec in sorted(records, key=depth, reverse=True):
        key = _rel_key(rec.rel_path)
        if not key or key not in relevant:
            continue
        abs_dir = _abs_under_root(root_abs, rec.rel_path)
        if abs_dir is None:
            kept_notes.append(f"文件夹「{rec.rel_path}」不在允许的范围内，已跳过清理。")
            continue
        purpose = rec.purpose or ""
        if purpose == "preexisting":
            if _hop_untrusted(root_abs, abs_dir):
                kept_notes.append(
                    f"原来就有的文件夹「{rec.rel_path}」现在是链接或联接，已跳过清理。")
            elif os.path.lexists(abs_dir):
                kept_notes.append(f"原来就有的文件夹「{rec.rel_path}」已保留。")
            continue
        if purpose != "organize":
            kept_notes.append(
                f"文件夹「{rec.rel_path}」在整理记录里没有足够信息确认是归档盒创建的，已保留。")
            continue
        if _hop_untrusted(root_abs, abs_dir) or not _is_within_root(abs_dir, root_abs):
            kept_notes.append(
                f"文件夹「{rec.rel_path}」现在是链接或联接，已跳过清理，没有顺着链接删除。")
            continue
        state = _identity_state(abs_dir, rec, volume_id)
        if state == "absent":
            continue
        if state == "missing":
            kept_notes.append(
                f"文件夹「{rec.rel_path}」在整理记录里没有足够信息确认是归档盒创建的，已保留。")
            continue
        if state == "link":
            kept_notes.append(
                f"文件夹「{rec.rel_path}」现在是链接或联接，已跳过清理，没有顺着链接删除。")
            continue
        if state != "ok":
            kept_notes.append(
                f"文件夹「{rec.rel_path}」已经不是整理时创建的那个，已跳过清理。")
            continue
        if _dir_still_needed(storage, abs_dir):
            kept_notes.append(f"文件夹「{rec.rel_path}」还有其他整理结果，已保留。")
            continue
        if (rec.dev is not None and rec.ino is not None
                and _other_batch_owns_inode(storage, batch_id, rec.dev, rec.ino)):
            kept_notes.append(f"文件夹「{rec.rel_path}」还有其他整理批次在使用，已保留。")
            continue
        outcome = _retained_dir_reason(abs_dir, rec.dev, rec.ino, rec.birth_ns)
        if outcome == "unbound":
            kept_notes.append(
                f"文件夹「{rec.rel_path}」是这次整理新建的，现在是空的。"
                "删除没法准确对应到这个文件夹，所以先保留。空着的话可以自己删掉。")
        elif outcome == "nonempty":
            kept_notes.append(f"文件夹「{rec.rel_path}」里还有其他内容，已保留。")
        elif outcome == "changed":
            kept_notes.append(
                f"文件夹「{rec.rel_path}」已经不是整理时创建的那个，已跳过清理。")
        elif outcome == "link":
            kept_notes.append(
                f"文件夹「{rec.rel_path}」现在是链接或联接，已跳过清理，没有顺着链接删除。")
        elif outcome == "missing":
            kept_notes.append(
                f"文件夹「{rec.rel_path}」在整理记录里没有足够信息确认是归档盒创建的，"
                "已保留。")
        else:
            kept_notes.append(f"文件夹「{rec.rel_path}」暂时无法读取，已保留。")
    notes.extend(kept_notes)


def acknowledge_batch_handled(storage: Storage, batch_id: int) -> None:
    """S3 / F-24：冲突批次的出口——用户确认已人工处理后不再反复询问。"""
    storage.acknowledge_conflict_batch(batch_id)


def _batch_is_finished(status: str) -> bool:
    """只有这次操作已经收束的批次才写完成时间。

    planning / executing / recovered_partial / partial_undone 还可能继续，
    写上完成时间会让下一次整理和旧批次分不清先后。
    """
    return status in (
        BATCH_DONE, BATCH_UNDONE, BATCH_PARTIAL, BATCH_CANCELLED,
        BATCH_CANCELLED_CLEAN, BATCH_PARTIAL_FAILED_UNDONE,
    )


_TMP_NAME = ".abtmp"


def _unlink_if_ours(path: str, our_ino: int, our_dev: int) -> None:
    """仅当 path 当前（当作普通目录项）指向我们创建的 inode 时才删除它。

    用 lstat 而不是 stat：路径若已被换成符号链接，其 inode 必然不是我们的，
    绝不能顺着链接去删目标文件。
    """
    try:
        st = os.lstat(win_long_path(path))
        if st.st_ino == our_ino and st.st_dev == our_dev:
            os.unlink(win_long_path(path))
    except OSError:
        pass


def _write_all(fd: int, data: bytes) -> tuple[bool, str]:
    """一次写必须写满；短写或异常都视为失败。

    小写入在普通文件上通常一次写完。这里不接受短写：宁可整次移动失败并
    回滚，也不留下半截目标却把它记成已移动。
    """
    try:
        written = os.write(fd, data)
    except OSError as e:
        return False, str(e)
    if written != len(data):
        return False, f"写入不完整（{written}/{len(data)} 字节）"
    return True, ""


def _restore_to_path(read_fd: int, target_path: str, expected_size: int,
                     mode: int, atime_ns: int, mtime_ns: int,
                     root: str) -> tuple[bool, str]:
    """把仍打开的 fd 里的字节重新落成 target_path 上的普通文件。

    用于「目标目录项在删源之后被换走」的恢复：src 已被删除，目标目录项
    也不再属于我们，但目标 inode 仍被 fd 持有，字节还能读出来。这里用
    O_CREAT|O_EXCL|O_NOFOLLOW 重建源路径，绝不覆盖任何已存在的文件；
    真实路径越出 root 时放弃。
    """
    nofollow = getattr(os, "O_NOFOLLOW", 0)
    binary = getattr(os, "O_BINARY", 0)
    try:
        os.lseek(read_fd, 0, os.SEEK_SET)
    except OSError as e:
        return False, f"无法读回原内容：{e}"

    if not _is_within_root(target_path, root):
        return False, "写回路径越出整理空间"

    try:
        out_fd = os.open(
            win_long_path(target_path),
            os.O_CREAT | os.O_EXCL | os.O_WRONLY | nofollow | binary,
            0o600,
        )
    except OSError as e:
        return False, f"无法重建源文件：{e}"

    try:
        out_st = os.fstat(out_fd)
    except OSError as e:
        try:
            os.close(out_fd)
        except OSError:
            pass
        return False, f"无法读取重建文件属性：{e}"

    def _drop() -> None:
        try:
            os.close(out_fd)
        except OSError:
            pass
        _unlink_if_ours(target_path, out_st.st_ino, out_st.st_dev)

    # 创建后再核边界：父目录可能在打开前被换链
    if not _is_within_root(target_path, root):
        _drop()
        return False, "写回路径在创建后越出整理空间"

    total = 0
    try:
        while True:
            chunk = os.read(read_fd, 1024 * 1024)
            if not chunk:
                break
            ok_chunk, chunk_err = _write_all(out_fd, chunk)
            if not ok_chunk:
                _drop()
                return False, f"写回源文件失败：{chunk_err}"
            total += len(chunk)
        if total != expected_size:
            _drop()
            return False, f"写回源文件大小不一致（{total}/{expected_size} 字节）"
        fchmod = getattr(os, "fchmod", None)
        if fchmod is not None:
            fchmod(out_fd, mode)
        else:
            os.chmod(win_long_path(target_path), mode)
        try:
            os.utime(out_fd, ns=(atime_ns, mtime_ns))
        except (TypeError, NotImplementedError):
            os.utime(win_long_path(target_path), ns=(atime_ns, mtime_ns))
        os.fsync(out_fd)
    except OSError as e:
        _drop()
        return False, f"写回源文件失败：{e}"
    if not _path_is_inode(target_path, out_st):
        try:
            os.close(out_fd)
        except OSError:
            pass
        return False, "写回路径在完成后被替换"
    try:
        os.close(out_fd)
    except OSError:
        pass
    return True, ""


_RENAME_EXCL = 0x4
_renamex_np = None
_renamex_checked = False


def _open_source_shared(path: str) -> int:
    """打开移动的源文件，返回只读 fd。

    Windows 上必须带 FILE_SHARE_DELETE：Python 的 os.open 不共享删除，
    句柄未关时 MoveFileExW / unlink 会以 WinError 32 失败。这里用
    CreateFileW 显式申请「读/写/删除」共享，再包装成普通 fd。
    其他平台保持原来的 O_NOFOLLOW 只读打开。
    """
    if sys.platform != "win32":
        nofollow = getattr(os, "O_NOFOLLOW", 0)
        binary = getattr(os, "O_BINARY", 0)
        return os.open(win_long_path(path), os.O_RDONLY | nofollow | binary)

    import ctypes
    import msvcrt
    from ctypes import wintypes

    generic_read = 0x80000000
    share_read = 0x00000001
    share_write = 0x00000002
    share_delete = 0x00000004
    open_existing = 3
    file_attribute_normal = 0x80
    invalid_handle = ctypes.c_void_p(-1).value

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    create_file = kernel32.CreateFileW
    create_file.argtypes = [
        wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p,
        wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE,
    ]
    create_file.restype = wintypes.HANDLE

    handle = create_file(
        win_long_path(path), generic_read,
        share_read | share_write | share_delete,
        None, open_existing, file_attribute_normal, None,
    )
    if not handle or handle == invalid_handle:
        err = ctypes.get_last_error()
        raise OSError(err, ctypes.FormatError(err).strip() or f"WinError {err}")
    try:
        return msvcrt.open_osfhandle(
            handle, os.O_RDONLY | getattr(os, "O_BINARY", 0))
    except OSError:
        kernel32.CloseHandle(handle)
        raise


def _rename_no_replace_windows(src_path: str, dst_path: str) -> tuple[str, str]:
    """Windows 同卷「目标存在就失败」的重命名。

    使用 MoveFileExW 且不带 MOVEFILE_REPLACE_EXISTING：目标名已存在时
    调用失败，绝不覆盖。返回值语义与 _rename_no_replace 一致。
    """
    import ctypes
    from ctypes import wintypes

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    move_file = kernel32.MoveFileExW
    move_file.argtypes = [wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD]
    move_file.restype = wintypes.BOOL

    if move_file(src_path, dst_path, 0):
        return "ok", ""
    err = ctypes.get_last_error()
    if err in (80, 183):          # ERROR_FILE_EXISTS / ERROR_ALREADY_EXISTS
        return "exists", ""
    if err == 17:                 # ERROR_NOT_SAME_DEVICE
        return "unsupported", "跨卷"
    if err == 32:                 # ERROR_SHARING_VIOLATION
        if os.path.lexists(dst_path):
            return "exists", ""
        return "error", "文件正被其他程序占用（WinError 32）"
    if err == 5:                  # ERROR_ACCESS_DENIED
        if os.path.lexists(dst_path):
            return "exists", ""
        return "error", "没有权限移动该文件（WinError 5）"
    return "error", f"MoveFileExW 失败（WinError {err}）"


def _rename_no_replace(src_path: str, dst_path: str) -> tuple[str, str]:
    """同卷「目标存在就失败」的重命名。

    返回值：("ok"|"exists"|"unsupported"|"error", 说明)。
    macOS 使用 renamex_np(RENAME_EXCL, 0x4)：目标名已存在时返回 EEXIST，
    绝不覆盖；Windows 使用不带 REPLACE_EXISTING 的 MoveFileExW。
    不回退到 os.replace / os.rename（它们的覆盖语义会丢文件）。
    """
    global _renamex_np, _renamex_checked
    if sys.platform == "win32":
        return _rename_no_replace_windows(src_path, dst_path)
    if sys.platform != "darwin":
        return "unsupported", "当前平台没有 renamex_np"
    if not _renamex_checked:
        _renamex_checked = True
        try:
            import ctypes
            libc = ctypes.CDLL(None, use_errno=True)
            fn = libc.renamex_np
            fn.argtypes = [ctypes.c_char_p, ctypes.c_char_p, ctypes.c_uint]
            fn.restype = ctypes.c_int
            _renamex_np = fn
        except (OSError, AttributeError, ImportError, TypeError):
            _renamex_np = None
    if _renamex_np is None:
        return "unsupported", "当前平台没有 renamex_np"

    import ctypes
    ret = _renamex_np(os.fsencode(src_path), os.fsencode(dst_path), _RENAME_EXCL)
    if ret == 0:
        return "ok", ""
    err = ctypes.get_errno()
    if err == errno.EEXIST:
        return "exists", ""
    if err in (errno.EXDEV, errno.ENOTSUP, errno.EINVAL, errno.ENOSYS, errno.ENOTTY):
        return "unsupported", os.strerror(err)
    return "error", f"{os.strerror(err)}（errno={err}）"


def _link_backup(tmp_path: str, tmp_st, dst_path: str,
                 root: str) -> tuple[str, int, int, str]:
    """给临时副本做一个同 inode 的硬链接备份（不复制数据、不读入内存）。

    返回 (绝对路径, inode, 设备号, 相对 root 路径)；失败返回空串。
    备份名固定为 `.abkeep`（占用时递增），便于写入历史与错误提示。
    """
    if not _path_is_inode(tmp_path, tmp_st):
        return "", -1, -1, ""
    base_dir = os.path.dirname(dst_path) or root
    counter = 0
    while True:
        name = ".abkeep" if counter == 0 else f".abkeep{counter}"
        backup = os.path.join(base_dir, name)
        if not _is_within_root(backup, root):
            return "", -1, -1, ""
        try:
            os.link(win_long_path(tmp_path), win_long_path(backup))
            st = os.lstat(win_long_path(backup))
            return backup, st.st_ino, st.st_dev, os.path.relpath(backup, root)
        except FileExistsError:
            counter += 1
            if counter > 100:
                return "", -1, -1, ""
        except OSError:
            return "", -1, -1, ""


def _spill_from_fd(read_fd: int, dst_path: str, root: str,
                   size: int, mode: int, atime_ns: int, mtime_ns: int) -> tuple[str, str]:
    """把 fd 里的完整原件另存为同目录下的 .abkeep（流式，不读进内存）。

    返回 (相对 root 的路径, 错误说明)。失败时不返回路径。
    """
    base_dir = os.path.dirname(dst_path) or root
    nofollow = getattr(os, "O_NOFOLLOW", 0)
    binary = getattr(os, "O_BINARY", 0)
    name = ".abkeep"
    counter = 0
    while True:
        spill_path = os.path.join(base_dir, name if counter == 0 else f".abkeep{counter}")
        try:
            out_fd = os.open(win_long_path(spill_path),
                             os.O_CREAT | os.O_EXCL | os.O_WRONLY | nofollow | binary,
                             0o600)
            break
        except FileExistsError:
            counter += 1
            if counter > 100:
                return "", "无法创建 .abkeep（同名文件过多）"
        except OSError as e:
            return "", f"无法创建 .abkeep：{e}"

    try:
        out_st = os.fstat(out_fd)
        if not _is_within_root(spill_path, root):
            _unlink_if_ours(spill_path, out_st.st_ino, out_st.st_dev)
            return "", ".abkeep 路径越出整理空间"
        os.lseek(read_fd, 0, os.SEEK_SET)
        total = 0
        while True:
            chunk = os.read(read_fd, 1024 * 1024)
            if not chunk:
                break
            ok_chunk, chunk_err = _write_all(out_fd, chunk)
            if not ok_chunk:
                _unlink_if_ours(spill_path, out_st.st_ino, out_st.st_dev)
                return "", f"写 .abkeep 失败：{chunk_err}"
            total += len(chunk)
        if total != size:
            _unlink_if_ours(spill_path, out_st.st_ino, out_st.st_dev)
            return "", f".abkeep 大小不一致（{total}/{size} 字节）"
        fchmod = getattr(os, "fchmod", None)
        if fchmod is not None:
            fchmod(out_fd, mode)
        try:
            os.utime(out_fd, ns=(atime_ns, mtime_ns))
        except (TypeError, NotImplementedError):
            os.utime(win_long_path(spill_path), ns=(atime_ns, mtime_ns))
        os.fsync(out_fd)
    except OSError as e:
        _unlink_if_ours(spill_path, out_st.st_ino, out_st.st_dev)
        return "", f"写 .abkeep 失败：{e}"
    finally:
        try:
            os.close(out_fd)
        except OSError:
            pass
    return os.path.relpath(spill_path, root), ""


def _move_package(src_path: str, dst_path: str, root: str) -> tuple[bool, str, bool]:
    """把一个文件夹整包改名到目标位置。目标已存在时不覆盖。

    返回 (是否成功, 说明, 是否因为目标已存在而没动)。
    同一块磁盘上改不了名时，逐个普通文件复制过去再删原件。
    """
    if not _is_within_root(src_path, root) or not _is_within_root(dst_path, root):
        return False, "整包路径越出整理空间，未移动", False
    if os.path.islink(src_path) or _is_junction(src_path) or not os.path.isdir(src_path):
        return False, "整包来源不是普通文件夹，未移动", False
    if os.path.lexists(dst_path):
        return False, "目标位置已存在，为避免覆盖未移动", True
    src_key = os.path.normcase(os.path.abspath(src_path))
    dst_key = os.path.normcase(os.path.abspath(dst_path))
    if dst_key == src_key or dst_key.startswith(src_key + os.sep):
        return False, "目标落在被移动的文件夹里面，未移动", False
    status, detail = _rename_no_replace(
        win_long_path(src_path), win_long_path(dst_path))
    if status == "ok":
        if os.path.isdir(dst_path) and not os.path.exists(src_path):
            return True, "", False
        return False, "重命名后文件夹不在目标位置，未继续处理", False
    if status == "exists":
        return False, "目标位置已存在，为避免覆盖未移动", True
    if status == "unsupported":
        return _copy_package_across_volumes(src_path, dst_path, root)
    return False, f"整包移动失败：{detail or '重命名没有完成'}", False


@dataclass
class _PackageCopy:
    rel: str
    src: str
    dest: str
    src_ino: int
    src_dev: int
    dest_ino: int
    dest_dev: int


def _copy_package_across_volumes(src_path: str, dst_path: str, root: str
                                 ) -> tuple[bool, str, bool]:
    """同一块磁盘上无法改名时，按清单复制普通文件，再只删除这份清单。

    符号链接和特殊文件整包留下。复制没完成时只删本次创建的 inode，原文件夹不动。
    原件没删干净时不记为已移动。这时不要再说文件夹仍在原处。
    """
    if os.path.lexists(dst_path):
        return False, "目标位置已存在，为避免覆盖未移动", True
    try:
        directories, files = _package_tree(src_path, root)
    except OSError as exc:
        return False, str(exc), False
    try:
        os.mkdir(dst_path)
    except OSError as exc:
        return False, f"无法创建目标文件夹：{exc}", False
    made_dirs = [dst_path]
    copied: list[_PackageCopy] = []
    try:
        for rel_dir in directories:
            target_dir = os.path.join(dst_path, rel_dir)
            if not _is_within_root(target_dir, root):
                raise OSError("目标文件夹越出整理空间")
            os.mkdir(target_dir)
            made_dirs.append(target_dir)
        for rel, src_file in files:
            dest_file = os.path.join(dst_path, rel)
            src_ino, src_dev, dest_ino, dest_dev = _copy_regular_within(
                src_file, dest_file, root)
            copied.append(_PackageCopy(
                rel, src_file, dest_file, src_ino, src_dev, dest_ino, dest_dev))
    except OSError as exc:
        _rollback_package_copy(copied, made_dirs)
        return False, f"整包跨卷复制没有完成，原文件夹仍在原处：{exc}", False
    try:
        for item in copied:
            current = os.lstat(win_long_path(item.src))
            if (not stat.S_ISREG(current.st_mode)
                    or current.st_ino != item.src_ino
                    or current.st_dev != item.src_dev):
                raise OSError(f"源文件在复制后变了，未删除：{item.rel}")
            os.unlink(win_long_path(item.src))
        for rel_dir in reversed(directories):
            os.rmdir(os.path.join(src_path, rel_dir))
        os.rmdir(src_path)
    except OSError as exc:
        return False, (
            f"文件已复制到目标，但原文件夹没有全部删除：{exc}。"
            "请核对两边，这次不记为已移动。"
        ), False
    if os.path.isdir(dst_path) and not os.path.exists(src_path):
        return True, "", False
    return False, "跨卷复制后文件夹不在目标位置", False


def _package_tree(src_path: str, root: str) -> tuple[list[str], list[tuple[str, str]]]:
    """一次走完。返回要建的相对目录，以及要复制的普通文件。"""
    directories: list[str] = []
    files: list[tuple[str, str]] = []
    for dirpath, dirnames, filenames in os.walk(src_path, followlinks=False):
        if not _is_within_root(dirpath, root):
            raise OSError("整包路径越出整理空间，未移动")
        rel_dir = os.path.relpath(dirpath, src_path)
        if rel_dir != ".":
            directories.append(rel_dir)
        for name in list(dirnames):
            path = os.path.join(dirpath, name)
            if os.path.islink(path) or _is_junction(path):
                raise OSError("整包里有符号链接或特殊文件，跨卷未移动")
            if not _is_within_root(path, root):
                raise OSError("整包路径越出整理空间，未移动")
        for name in filenames:
            path = os.path.join(dirpath, name)
            if os.path.islink(path) or not stat.S_ISREG(os.lstat(path).st_mode):
                raise OSError("整包里有符号链接或特殊文件，跨卷未移动")
            if not _is_within_root(path, root):
                raise OSError("整包路径越出整理空间，未移动")
            files.append((os.path.relpath(path, src_path), path))
    return directories, files


def _rollback_package_copy(copied: list[_PackageCopy], made_dirs: list[str]) -> None:
    """只删这次创建的文件 inode，再删空目录。换过目录项的文件留着。"""
    for item in reversed(copied):
        _unlink_if_ours(item.dest, item.dest_ino, item.dest_dev)
    for directory in sorted(made_dirs, key=lambda path: path.count(os.sep), reverse=True):
        try:
            os.rmdir(directory)
        except OSError:
            pass


def _copy_regular_within(src_path: str, dst_path: str, root: str
                         ) -> tuple[int, int, int, int]:
    """复制一个普通文件。返回源和目标的 inode、设备号。

    内容按读到的字节核对，不只比大小。失败时只删本次创建的目标 inode。
    """
    if os.path.lexists(dst_path):
        raise OSError("目标文件已存在")
    if not _is_within_root(src_path, root) or not _is_within_root(dst_path, root):
        raise OSError("复制路径越出整理空间")
    nofollow = getattr(os, "O_NOFOLLOW", 0)
    binary = getattr(os, "O_BINARY", 0)
    src_fd = os.open(win_long_path(src_path), os.O_RDONLY | nofollow | binary)
    dst_fd = -1
    dest_ino = -1
    dest_dev = -1
    try:
        src_st = os.fstat(src_fd)
        if not stat.S_ISREG(src_st.st_mode):
            raise OSError("不是普通文件")
        dst_fd = os.open(
            win_long_path(dst_path),
            os.O_RDWR | os.O_CREAT | os.O_EXCL | nofollow | binary,
            stat.S_IMODE(src_st.st_mode),
        )
        dest_st = os.fstat(dst_fd)
        dest_ino = dest_st.st_ino
        dest_dev = dest_st.st_dev
        digest = hashlib.sha256()
        remaining = src_st.st_size
        while remaining:
            chunk = os.read(src_fd, min(1024 * 1024, remaining))
            if not chunk:
                break
            ok_chunk, chunk_err = _write_all(dst_fd, chunk)
            if not ok_chunk:
                raise OSError(chunk_err or "写入不完整")
            digest.update(chunk)
            remaining -= len(chunk)
        if remaining:
            raise OSError("源文件没有读完")
        os.fsync(dst_fd)
        os.lseek(dst_fd, 0, os.SEEK_SET)
        written = hashlib.sha256()
        left = src_st.st_size
        while left:
            chunk = os.read(dst_fd, min(1024 * 1024, left))
            if not chunk:
                break
            written.update(chunk)
            left -= len(chunk)
        if left or written.digest() != digest.digest():
            raise OSError("复制后内容不一致")
        return src_st.st_ino, src_st.st_dev, dest_ino, dest_dev
    except OSError:
        if dst_fd >= 0:
            try:
                os.close(dst_fd)
            except OSError:
                pass
            dst_fd = -1
        if dest_ino >= 0:
            _unlink_if_ours(dst_path, dest_ino, dest_dev)
        raise
    finally:
        try:
            os.close(src_fd)
        except OSError:
            pass
        if dst_fd >= 0:
            try:
                os.close(dst_fd)
            except OSError:
                pass


def _move_file_between_roots(src_path: str, dst_path: str,
                            src_root: str, dst_root: str
                            ) -> tuple[bool, str, bool]:
    """双根同盘：把一个文件直接改名到另一个根。

    两个根各自的真实路径边界都先核对；目标已存在时不覆盖。
    改名结果不确定时保留两边现有文件、返回失败，绝不装作成功。
    """
    if not _is_within_root(src_path, src_root):
        return False, f"源路径越出整理空间：{src_path}", False
    if not _is_within_root(dst_path, dst_root):
        return False, f"目标路径越出目标文件夹：{dst_path}", False
    if os.path.lexists(win_long_path(dst_path)):
        return False, "目标路径已存在，为避免覆盖未移动", True
    status, detail = _rename_no_replace(
        win_long_path(src_path), win_long_path(dst_path))
    if status == "exists":
        return False, "目标路径已存在，为避免覆盖未移动", True
    if status == "ok":
        if (not os.path.lexists(win_long_path(src_path))
                and os.path.lexists(win_long_path(dst_path))):
            return True, "", False
        return False, (
            "改名后源和目标的状态不对（请先核对两边，本次不计为已移动）"), False
    return False, (
        f"这个位置暂时不能直接移过去（{detail or '系统不支持改名'}）；"
        "文件仍在原处，本次不计为已移动"), False


def _move_package_between_roots(src_path: str, dst_path: str,
                               src_root: str, dst_root: str
                               ) -> tuple[bool, str, bool]:
    """双根同盘：把一个文件夹整包改名到另一个根；目标已存在时不覆盖。"""
    if not _is_within_root(src_path, src_root):
        return False, f"源路径越出整理空间：{src_path}", False
    if not _is_within_root(dst_path, dst_root):
        return False, f"目标路径越出目标文件夹：{dst_path}", False
    if (os.path.islink(src_path) or _is_junction(src_path)
            or not os.path.isdir(src_path)):
        return False, "整包来源不是普通文件夹，未移动", False
    if os.path.lexists(win_long_path(dst_path)):
        return False, "目标位置已存在，为避免覆盖未移动", True
    src_key = os.path.normcase(os.path.abspath(src_path))
    dst_key = os.path.normcase(os.path.abspath(dst_path))
    if dst_key == src_key or dst_key.startswith(src_key + os.sep):
        return False, "目标落在被移动的文件夹里面，未移动", False
    status, detail = _rename_no_replace(
        win_long_path(src_path), win_long_path(dst_path))
    if status == "ok":
        if os.path.isdir(dst_path) and not os.path.exists(src_path):
            return True, "", False
        return False, "重命名后文件夹不在目标位置，未继续处理", False
    if status == "exists":
        return False, "目标位置已存在，为避免覆盖未移动", True
    return False, (
        f"这个位置暂时不能直接移过去（{detail or '系统不支持整包改名'}）；"
        "文件夹仍在原处，本次不计为已移动"), False


def _move_file(src_path: str, dst_path: str, root: str,
               on_tmp_ready: Optional[Callable[[str], None]] = None
               ) -> tuple[bool, str, bool]:
    """同卷优先重命名（RENAME_EXCL），跨卷/不可用时才复制。"""
    if not _is_within_root(src_path, root):
        return False, f"源路径越出整理空间：{src_path}", False
    if not _is_within_root(dst_path, root):
        return False, f"目标路径越出整理空间：{dst_path}", False

    try:
        src_fd = _open_source_shared(src_path)
    except OSError as e:
        return False, f"无法打开源文件：{e}", False
    try:
        src_st = os.fstat(src_fd)
        src_size = src_st.st_size
        src_mode = stat.S_IMODE(src_st.st_mode)
        src_atime_ns = src_st.st_atime_ns
        src_mtime_ns = src_st.st_mtime_ns
    except OSError as e:
        try:
            os.close(src_fd)
        except OSError:
            pass
        return False, f"无法读取源文件属性：{e}", False

    def _close_src() -> None:
        try:
            os.close(src_fd)
        except OSError:
            pass

    # ---- 重命名前：源目录项必须仍是本次打开的 inode ----
    if not _path_is_inode(src_path, src_st):
        # 不调用重命名、不删被换入的文件；把 fd 里的完整原件流式落盘，
        # 并把相对路径写入 actions.temp_rel，保证重启后还能找回原字节。
        saved, s_err = _spill_from_fd(
            src_fd, dst_path, root, src_size, src_mode,
            src_atime_ns, src_mtime_ns)
        _close_src()
        if saved:
            if on_tmp_ready is not None:
                try:
                    on_tmp_ready(saved)
                except Exception:
                    pass
            return False, (
                "源路径已不是本次打开的文件（目录项被替换），未重命名，换入文件原样保留；"
                f"原字节已另存为：{os.path.join(root, saved)}"
            ), False
        return False, (
            "源路径已不是本次打开的文件（目录项被替换），未重命名，换入文件原样保留；"
            f"另存原字节失败：{s_err}"
        ), False

    status, detail = _rename_no_replace(win_long_path(src_path), win_long_path(dst_path))
    if status == "ok":
        # 成功：目录项换名，字节仍在原 inode。核对目标确实是我们这个 inode。
        if _path_is_inode(dst_path, src_st):
            _close_src()
            return True, "", False
        # 源目录项在系统调用内被换掉：被换文件已落到目标名（原样保留），
        # 本次原件仍在 fd 里，写回源路径；失败则另存 .abkeep。
        restored, r_err = _restore_to_path(
            src_fd, src_path, src_size, src_mode,
            src_atime_ns, src_mtime_ns, root)
        if restored:
            _close_src()
            return False, (
                "源目录项在重命名内被替换，被换入文件已原样留在目标路径；"
                "原内容已写回源路径，本次不计为已移动"
            ), False
        saved, s_err = _spill_from_fd(
            src_fd, dst_path, root, src_size, src_mode,
            src_atime_ns, src_mtime_ns)
        _close_src()
        if saved:
            if on_tmp_ready is not None:
                try:
                    on_tmp_ready(saved)
                except Exception:
                    pass
            return False, (
                f"源目录项在重命名内被替换，原内容写回失败（{r_err}）。"
                f"原字节已另存为：{os.path.join(root, saved)}"
            ), False
        return False, (
            f"源目录项在重命名内被替换，原内容写回失败（{r_err}），"
            f"另存也失败（{s_err}）"
        ), False
    if status == "exists":
        _close_src()
        return False, "目标路径已存在，为避免覆盖未移动", True
    if status == "error":
        _close_src()
        return False, f"重命名失败：{detail}", False

    # ---- 跨卷/平台不支持：流式复制路径 ----
    _close_src()
    return _copy_then_replace(src_path, dst_path, root, on_tmp_ready=on_tmp_ready)


def _copy_then_replace(src_path: str, dst_path: str, root: str,
                       on_tmp_ready: Optional[Callable[[str], None]] = None
                       ) -> tuple[bool, str, bool]:
    """不覆盖的移动：源 → 临时副本 → 独占创建目标 → 直接写 fd → 两次身份核对 → 删源。

    本轮修复的安全约束（对应审计反例 D1–D4）：
      - 短写与指纹失败：os.write 必须写满整块，短写即失败；临时副本 SHA
        读不出来时不跳过核验、不删源；复制后源被改则回滚目标、保留源。
      - 临时文件不得越界：不再用 shutil.copy2 写一个可能是符号链接的路径；
        用 O_CREAT|O_EXCL|O_NOFOLLOW 建普通文件，创建前、写入前都核对
        realpath 仍在 root 内。失败清理只删本次自己创建的 inode。
      - 身份核对之后再核对：删源之前再 stat 一次目标，inode/设备号不一致
        就不删源、不记 moved（撤销同理不记 undone）。
      - 权限与 mtime：新文件不是 rename 来的，确认 inode 属于本次创建后，
        用 fchmod/futimens 显式恢复源文件的权限位与 mtime。
      - 删源之后仍要核对一次（D5）：目标 fd 保持打开，直到原字节已经读入内存；
        unlink(源) 返回后立刻 lstat 目标并与 fd 比 inode/设备号。目录项被
        换掉时不碰被换上的文件，用仍打开的 fd 把原字节写回源路径；写回
        失败就保留临时副本并在错误里给出路径，绝不返回成功。
      - 清理之后再核对一次（D6）：删源后的核对通过时，先把 fd 里的字节读进
        内存，再删除临时副本并关闭句柄，然后重新 lstat。目录项已变就用
        内存写回源路径；写回失败则落到整理空间内的新文件并报路径。这次
        lstat 仍指向本次 inode 时立刻返回成功，后面不再删除任何副本。

    返回 (是否成功, 错误说明, 是否为"目标已存在"冲突)。
    """
    nofollow = getattr(os, "O_NOFOLLOW", 0)
    binary = getattr(os, "O_BINARY", 0)

    # ---- 源边界与源句柄：一次打开，后续读写都基于这个 fd ----
    if not _is_within_root(src_path, root):
        return False, f"源路径越出整理空间：{src_path}", False
    try:
        src_fd = _open_source_shared(src_path)
    except OSError as e:
        return False, f"无法打开源文件：{e}", False
    try:
        src_st = os.fstat(src_fd)
        src_size = src_st.st_size
        src_mode = stat.S_IMODE(src_st.st_mode)
        src_atime_ns = src_st.st_atime_ns
        src_mtime_ns = src_st.st_mtime_ns
    except OSError as e:
        try:
            os.close(src_fd)
        except OSError:
            pass
        return False, f"无法读取源文件属性：{e}", False

    def _close_src() -> None:
        try:
            os.close(src_fd)
        except OSError:
            pass

    # ---- 临时文件：短名 + 独占 + 不跟随符号链接 ----
    # C4：用固定短名，255 字节目标文件名也能放下临时副本。
    dst_dir = os.path.dirname(dst_path) or "."
    tmp_path = os.path.join(dst_dir, _TMP_NAME)
    if not _is_within_root(tmp_path, root):
        _close_src()
        return False, f"临时文件路径越出整理空间：{tmp_path}", False

    try:
        tmp_fd = os.open(
            win_long_path(tmp_path),
            os.O_CREAT | os.O_EXCL | os.O_WRONLY | nofollow | binary,
            0o600,
        )
    except FileExistsError:
        # O_EXCL 对符号链接（含悬空链接）同样返回 EEXIST；绝不复用未知文件。
        _close_src()
        return False, "临时文件 .abtmp 已存在（或为符号链接），为避免误用未移动", False
    except OSError as e:
        _close_src()
        return False, f"无法创建临时文件：{e}", False

    # 创建后再核一次边界：父目录可能在打开前被换成空间外链接。
    if not _is_within_root(tmp_path, root):
        try:
            tmp_st = os.fstat(tmp_fd)
            _unlink_if_ours(tmp_path, tmp_st.st_ino, tmp_st.st_dev)
        except OSError:
            pass
        try:
            os.close(tmp_fd)
        except OSError:
            pass
        _close_src()
        return False, "临时文件在创建后越出整理空间（符号链接逃逸）", False

    # ---- 复制源 → 临时文件（写满 + 同时算指纹 + 核对总字节数）----
    copy_err = ""
    copied = 0
    try:
        while True:
            chunk = os.read(src_fd, 1024 * 1024)
            if not chunk:
                break
            ok_chunk, chunk_err = _write_all(tmp_fd, chunk)
            if not ok_chunk:
                copy_err = f"写临时文件失败：{chunk_err}"
                break
            copied += len(chunk)
        if not copy_err and copied != src_size:
            copy_err = f"临时副本大小不一致（{copied}/{src_size} 字节）"
        if not copy_err:
            os.fsync(tmp_fd)
    except OSError as e:
        copy_err = f"读取源文件失败：{e}"

    try:
        tmp_st = os.fstat(tmp_fd)
    except OSError:
        tmp_st = None
    try:
        os.close(tmp_fd)
    except OSError:
        pass

    if copy_err:
        if tmp_st is not None:
            _unlink_if_ours(tmp_path, tmp_st.st_ino, tmp_st.st_dev)
        _close_src()
        return False, copy_err, False
    if tmp_st is None:
        _close_src()
        return False, "无法读取临时文件属性", False

    # 临时文件路径必须仍指向我们刚写的 inode
    if not _path_is_inode(tmp_path, tmp_st):
        _unlink_if_ours(tmp_path, tmp_st.st_ino, tmp_st.st_dev)
        _close_src()
        return False, "临时文件在写入后被替换，为避免误用未移动", False

    # ---- 临时副本指纹：读不出来就失败，绝不跳过内容核验 ----
    tmp_sha = sha256_file(tmp_path)
    if tmp_sha is None:
        _unlink_if_ours(tmp_path, tmp_st.st_ino, tmp_st.st_dev)
        _close_src()
        return False, "临时副本内容无法读取核验，为避免丢文件未移动", False

    # 动源之前：把临时副本的相对路径写入 history.db（重启后凭此列找原件）
    if on_tmp_ready is not None:
        try:
            on_tmp_ready(os.path.relpath(tmp_path, root))
        except Exception as e:  # 写库失败不能继续动源
            _unlink_if_ours(tmp_path, tmp_st.st_ino, tmp_st.st_dev)
            _close_src()
            return False, f"临时副本路径写入历史失败：{e}", False

    def _clear_tmp_record() -> None:
        if on_tmp_ready is not None:
            try:
                on_tmp_ready("")
            except Exception:
                pass

    def _rollback_tmp() -> None:
        _unlink_if_ours(tmp_path, tmp_st.st_ino, tmp_st.st_dev)
        _clear_tmp_record()

    # ---- 目标创建前边界 ----
    if not _is_within_root(dst_path, root):
        _rollback_tmp()
        _close_src()
        return False, f"目标路径越出整理空间：{dst_path}", False

    try:
        dst_fd = os.open(
            win_long_path(dst_path),
            os.O_CREAT | os.O_EXCL | os.O_RDWR | nofollow | binary,
            0o600,
        )
    except FileExistsError:
        _rollback_tmp()
        _close_src()
        return False, "目标路径已存在，为避免覆盖未移动", True
    except OSError as e:
        # temp_rel 已登记：创建目标失败（含 ENOSPC）不得删除临时副本
        _close_src()
        return False, (
            f"无法独占创建目标：{e}；临时副本保留在：{tmp_path}"
        ), False

    try:
        dst_st = os.fstat(dst_fd)
        our_ino, our_dev = dst_st.st_ino, dst_st.st_dev
    except OSError:
        try:
            os.close(dst_fd)
        except OSError:
            pass
        _rollback_tmp()
        _close_src()
        return False, "无法读取目标文件属性", False

    def _close_dst() -> None:
        try:
            os.close(dst_fd)
        except OSError:
            pass

    # 创建后边界：目录可能在检查后被换成空间外链接，只删我们自己建的 inode。
    if not _is_within_root(dst_path, root):
        _close_dst()
        _unlink_if_ours(dst_path, our_ino, our_dev)
        _rollback_tmp()
        _close_src()
        return False, "目标路径在创建后越出整理空间（符号链接逃逸）", False

    # ---- 临时副本 → 目标 fd（写满，核对总字节数）----
    write_err = ""
    written = 0
    try:
        tmp_rd = os.open(win_long_path(tmp_path), os.O_RDONLY | nofollow | binary)
    except OSError as e:
        tmp_rd = -1
        write_err = f"无法读取临时副本：{e}"
    if not write_err:
        try:
            if not _fd_is_inode(tmp_rd, tmp_st):
                write_err = "临时副本在写入目标前被替换"
            else:
                while True:
                    chunk = os.read(tmp_rd, 1024 * 1024)
                    if not chunk:
                        break
                    ok_chunk, chunk_err = _write_all(dst_fd, chunk)
                    if not ok_chunk:
                        write_err = f"写入目标失败：{chunk_err}"
                        break
                    written += len(chunk)
                if not write_err and written != src_size:
                    write_err = f"目标大小不一致（{written}/{src_size} 字节）"
        finally:
            try:
                os.close(tmp_rd)
            except OSError:
                pass

    if write_err:
        # 只回滚本次创建的目标 inode；临时副本（temp_rel 已登记）必须保留
        _close_dst()
        _unlink_if_ours(dst_path, our_ino, our_dev)
        _close_src()
        return False, f"{write_err}；临时副本保留在：{tmp_path}", False

    # ---- 第一次身份核对：路径必须仍指向我们创建的 inode（C1）----
    if not _path_is_inode(dst_path, dst_st):
        _close_dst()
        _rollback_tmp()
        _close_src()
        return False, "目标占位在落盘期间被替换，为避免覆盖未移动", False

    # ---- 权限与 mtime：确认 inode 属于本次创建后显式恢复 ----
    # 先 fchmod 再关闭；mtime 用 futimens 语义（os.utime 接受 fd）一次设好。
    try:
        fchmod = getattr(os, "fchmod", None)
        if fchmod is not None:
            fchmod(dst_fd, src_mode)
        else:
            os.chmod(win_long_path(dst_path), src_mode)
        try:
            os.utime(dst_fd, ns=(src_atime_ns, src_mtime_ns))
        except (TypeError, NotImplementedError):
            # 某些平台不接受 fd：此时路径已核对过是我们刚创建的 inode
            os.utime(win_long_path(dst_path), ns=(src_atime_ns, src_mtime_ns))
    except OSError as e:
        _close_dst()
        _unlink_if_ours(dst_path, our_ino, our_dev)
        _rollback_tmp()
        _close_src()
        return False, f"恢复目标权限/时间失败：{e}", False

    # 目标 fd 从这里开始一直保持打开：即使目录项被摘掉，inode 里的字节
    # 仍可读回，用来把原内容写回源路径。

    # ---- 源内容核对：复制后被改就不删源 ----
    if not _is_within_root(src_path, root):
        _close_dst()
        _unlink_if_ours(dst_path, our_ino, our_dev)
        _rollback_tmp()
        _close_src()
        return False, "源路径在落盘期间越出整理空间", False
    src_sha = sha256_file(src_path)
    if src_sha is None or src_sha != tmp_sha:
        # 源被改/读不出：回滚目标（只删我们的 inode），保留源
        _close_dst()
        _unlink_if_ours(dst_path, our_ino, our_dev)
        _rollback_tmp()
        _close_src()
        return False, "源文件在复制后被修改或无法再次核验，已回滚目标并保留源文件", False

    # ---- 第二次身份核对：SHA 返回前后目标可能被换（D4a）----
    if not _path_is_inode(dst_path, dst_st):
        _close_dst()
        _rollback_tmp()
        _close_src()
        return False, "目标文件在内容核对后被替换，为避免覆盖未移动", False

    # ---- 删除源 ----
    if not _is_within_root(src_path, root):
        _close_dst()
        _unlink_if_ours(dst_path, our_ino, our_dev)
        _rollback_tmp()
        _close_src()
        return False, "源路径在删除前越出整理空间", False
    try:
        os.unlink(win_long_path(src_path))
    except OSError as e:
        # 只回滚本次创建的目标 inode；源保持原字节，临时副本保留（temp_rel 不清空）
        _close_dst()
        _unlink_if_ours(dst_path, our_ino, our_dev)
        _close_src()
        return False, (
            f"已复制但删除源失败（已回滚目标，源文件保留）：{e}；"
            f"临时副本保留在：{tmp_path}"
        ), False

    # ---- 删源返回后立刻核对目标目录项（D5）----
    # 仍打开的 dst_fd 持有目标 inode，src_fd 持有源 inode；两边都能流式读回。
    if not _path_is_inode(dst_path, dst_st):
        restore_ok, restore_err = _restore_to_path(
            src_fd, src_path, src_size, src_mode,
            src_atime_ns, src_mtime_ns, root)
        if not restore_ok:
            # 临时副本尚未删除，原字节仍在磁盘上；错误里写明路径
            _close_dst()
            _close_src()
            return False, (
                f"目标文件在删除源后被替换，原内容写回失败（{restore_err}）。"
                f"原字节仍在临时副本：{tmp_path}；源文件：{src_path}"
            ), False
        _rollback_tmp()
        _close_dst()
        _close_src()
        return False, (
            "目标文件在删除源后被替换，已把原内容写回源路径；"
            "未覆盖被换上的文件，本次不计为已移动"
        ), False

    # ---- D6：清理临时副本/关闭句柄也可能被换目标 ----
    # 先为临时副本做一次同 inode 的硬链接备份（.abkeep），删除临时名后
    # 备份仍可在磁盘上按路径读到；不把文件读进内存。
    backup_path, backup_ino, backup_dev, backup_rel = _link_backup(
        tmp_path, tmp_st, dst_path, root)
    if backup_path:
        if on_tmp_ready is not None:
            try:
                on_tmp_ready(backup_rel)
            except Exception:
                pass
        _unlink_if_ours(tmp_path, tmp_st.st_ino, tmp_st.st_dev)
    _close_dst()

    # 备份失败：不删除临时副本，也不把这次移动当成成功——
    # 先把源恢复出来，再把临时副本保留在磁盘上并报路径。
    if not backup_path:
        restore_ok, restore_err = _restore_to_path(
            src_fd, src_path, src_size, src_mode,
            src_atime_ns, src_mtime_ns, root)
        _close_src()
        if restore_ok:
            return False, (
                "无法为临时副本建立 .abkeep 备份，已把原内容写回源路径；"
                f"临时副本保留在：{tmp_path}"
            ), False
        return False, (
            f"无法为临时副本建立 .abkeep 备份，写回源路径也失败（{restore_err}）；"
            f"原字节保留在临时副本：{tmp_path}"
        ), False

    if _path_is_inode(dst_path, dst_st):
        _unlink_if_ours(backup_path, backup_ino, backup_dev)
        _clear_tmp_record()
        _close_src()
        return True, "", False

    # 目标目录项已被换：不碰被换上的文件，把原内容写回源路径。
    restore_ok, restore_err = _restore_to_path(
        src_fd, src_path, src_size, src_mode,
        src_atime_ns, src_mtime_ns, root)
    if restore_ok:
        _unlink_if_ours(backup_path, backup_ino, backup_dev)
        _clear_tmp_record()
        _close_src()
        return False, (
            "目标文件在清理临时副本或关闭句柄后被替换，"
            "已把原内容写回源路径；未覆盖被换上的文件，本次不计为已移动"
        ), False

    # 写回失败：磁盘上必须还有一份完整原件
    _close_src()
    return False, (
        f"目标文件在清理后被替换，写回源路径失败（{restore_err}）。"
        f"原字节已另存为：{backup_path}"
    ), False

    return True, "", False


def _fd_is_inode(fd: int, expected) -> bool:
    """fd 当前对应的 inode 是否就是 expected（来自 fstat 的 stat_result）。"""
    if expected is None:
        return False
    try:
        st = os.fstat(fd)
    except OSError:
        return False
    return st.st_ino == expected.st_ino and st.st_dev == expected.st_dev


def _path_is_inode(path: str, expected) -> bool:
    """路径当前（不跟随符号链接）指向的 inode 是否就是 expected。"""
    if expected is None:
        return False
    try:
        st = os.lstat(win_long_path(path))
    except OSError:
        return False
    return st.st_ino == expected.st_ino and st.st_dev == expected.st_dev


def _finalize_batch(storage: Storage, batch_id: int, result: ExecuteResult,
                    force_unfinished: bool = False):
    """根据执行结果更新批次最终状态。

    S1-02：force_unfinished=True（执行期间发生过写库失败）时，
    批次必须落在"未完成"状态并提交，绝不能标成 done。
    """
    if force_unfinished:
        final_status = BATCH_CANCELLED if result.was_cancelled else BATCH_PARTIAL
    elif result.was_cancelled:
        if result.moved == 0 and result.skipped == 0 and result.failed == 0:
            final_status = BATCH_CANCELLED_CLEAN
        else:
            final_status = BATCH_CANCELLED
    elif result.failed == 0 and result.skipped == 0 and result.cancelled == 0:
        final_status = BATCH_DONE
    else:
        final_status = BATCH_PARTIAL

    try:
        storage.update_batch_status(batch_id, final_status, finished_at=True)
        storage.conn.execute(
            "UPDATE batches SET summary = ? WHERE id = ?",
            (f"移动 {result.moved} / 跳过 {result.skipped} / 失败 {result.failed}"
             f" / 取消 {result.cancelled}"
             + ("（含写库失败，批次未完成）" if force_unfinished else ""),
             batch_id),
        )
        storage.conn.commit()
    except Exception as e:
        # 连最终状态都写不进去：尽力直接提交状态，至少不再静默吞掉
        try:
            storage.conn.execute(
                "UPDATE batches SET status = ? WHERE id = ?",
                (BATCH_PARTIAL, batch_id),
            )
            storage.conn.commit()
        except Exception:
            pass
        result.errors.append(f"标记批次最终状态失败：{e}")


def undo_is_available(storage: Storage) -> bool:
    """是否存在可撤销的最近批次（done 批次仍可手动撤销）。"""
    return storage.get_undoable_batch() is not None


def has_unrecovered_batch(storage: Storage) -> bool:
    """是否存在需要中断恢复的批次（executing/planning/partial/cancelled）。"""
    cur = storage.conn.execute(
        "SELECT COUNT(*) FROM batches WHERE status IN (?, ?, ?, ?)",
        (BATCH_PLANNING, BATCH_EXECUTING, BATCH_PARTIAL, BATCH_CANCELLED),
    )
    return cur.fetchone()[0] > 0


def interrupted_batch_id(storage: Storage) -> Optional[int]:
    """返回仍在执行中（上次运行被中断）的批次 ID；没有则 None。"""
    cur = storage.conn.execute(
        "SELECT id FROM batches WHERE status IN (?, ?) ORDER BY id DESC LIMIT 1",
        (BATCH_PLANNING, BATCH_EXECUTING),
    )
    row = cur.fetchone()
    return row[0] if row else None
