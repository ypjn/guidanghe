"""
归档盒 V0.2 — 整理计划模块

职责：在 scanner 结果之上，根据分类规则生成固定的整理计划。
纯逻辑模块，零副作用，不创建任何文件或目录。
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Tuple

from scanner import (ScanResult, FileEntry, classify_type, _prune_dirnames,
                     _looks_like_project_root)
from utils import sha256_file
from classification_config import (
    ClassificationConfig, CompiledConfig, classify_context, compile_config,
    match_long_term_rule, keyword_matches,
    INNER_KEEP, INNER_CLEAR,
    default_config, DEFAULT_SEMESTER_MAP, DEFAULT_TOP_DIRECTION,
    DEFAULT_SEMESTER_DIRS, DEFAULT_KEYWORD_TO_COURSE, DEFAULT_GENERIC_DIR,
    PENDING_DIRECTION, sanitize_component_name,
)


# ======================== 分类规则 ========================

@dataclass
class CourseRule:
    """一条课程关键词规则。"""
    keywords: List[str]   # 小写关键词列表，任一命中即触发
    course_name: str       # 目标课程名
    order: int = 0         # 在界面上的显示顺序（越小越优先）

    def matches(self, text_lower: str) -> bool:
        # S2-15：与推荐模式共用同一套关键词匹配（英文按词边界，
        # 中文允许紧邻数字/字母），不再用裸子串。
        return any(keyword_matches(text_lower, kw) for kw in self.keywords)

    def describe(self) -> str:
        """人类可读的规则描述。"""
        kws = " / ".join(self.keywords)
        return f"[{self.order}] 关键词「{kws}」→ {self.course_name}"


# 默认课程规则（用户可编辑）
DEFAULT_COURSE_RULES: List[CourseRule] = [
    CourseRule(keywords=["高数", "高等数学", "calculus"],
               course_name="高等数学", order=1),
    CourseRule(keywords=["aigc", "生成式人工智能", "ai"],
               course_name="AIGC", order=2),
    CourseRule(keywords=["线代", "线性代数", "linear"],
               course_name="线性代数", order=3),
    CourseRule(keywords=["概率", "统计", "probability"],
               course_name="概率论与统计", order=4),
    CourseRule(keywords=["物理", "physics"],
               course_name="大学物理", order=5),
    CourseRule(keywords=["英语", "english", "essay"],
               course_name="大学英语", order=6),
]

DEFAULT_UNCLASSIFIED = "未分类课程"

# 目标目录固定名
TARGET_ROOT = "_已整理"


# ======================== 分类模式 ========================

MODE_BY_TYPE = "by_type"           # 按类型：_已整理/{类型}/
MODE_BY_COURSE_THEN_TYPE = "by_course_then_type"  # 按课程再按类型：_已整理/{课程}/{类型}/
MODE_BY_DIRECTION_SEMESTER = "by_direction_semester"  # 按方向→学期→课程/类别，保留内部结构

MODE_LABELS = {
    MODE_BY_TYPE: "按类型",
    MODE_BY_COURSE_THEN_TYPE: "按课程再按类型",
    MODE_BY_DIRECTION_SEMESTER: "按方向/学期/类别（推荐）",
}

ALL_MODES = [MODE_BY_TYPE, MODE_BY_COURSE_THEN_TYPE, MODE_BY_DIRECTION_SEMESTER]


# ======================== 计划条目 ========================

@dataclass
class PlanItem:
    """整理计划中的单个文件条目。"""
    # 源信息（必填）
    file: FileEntry
    # 分类结果（必填）
    course: str                    # 课程名（按类型模式下为空字符串）
    file_type: str                 # 类型（复用 scanner 的 file_type）
    rule_applied: str              # 命中规则描述
    # 目标信息（必填）
    target_dir_rel: str            # 目标目录相对路径（不含文件名）
    target_filename: str           # 目标文件名（含扩展名），可能带 (1) (2)
    target_rel_path: str           # 目标完整相对路径 = target_dir_rel + "/" + target_filename
    # 可选字段（有默认值）
    rule_index: Optional[int] = None  # 命中规则的顺序号，None 表示未命中
    conflict_with_existing: bool = False  # 规划时目标路径已存在同名文件
    selected: bool = True          # 用户是否勾选
    # V0.4 新增：重复组信息（None 表示不是重复的）
    dup_group_id: Optional[str] = None   # 内容重复组标识，如 "g1" "g2"
    dup_count: int = 1                     # 同组有多少个文件（含自己）
    source_sha256: str = ""                # 源文件 SHA-256（供 executor 执行前核验）
    # V1.1 新增：上下文分类（方向/学期/类别/内部路径）
    # 仅在 MODE_BY_DIRECTION_SEMESTER 模式下填充，其他模式为 None / ""
    direction: Optional[str] = None   # 方向（课程 / 竞赛 / 项目 / 校园事务 / 待定）
    semester: Optional[str] = None    # 学期（2026秋-大二上 等，非课程方向为空）
    category: Optional[str] = None    # 具体类别（如"数据结构"、"APMCM 数学建模"）
    inner_path: Optional[str] = None  # 锚点之后的内部相对路径（用于保留目录内部结构）
    # V1.3：稳定的规则标识（命中的映射 / 兜底规则），供试运行统计与测试断言
    rule_key: str = ""
    # V1.4 单文件修正：自动分类快照（保留，恢复自动分类时用）
    auto_direction: Optional[str] = None
    auto_semester: Optional[str] = None
    auto_category: Optional[str] = None
    auto_inner_path: Optional[str] = None
    auto_rule_key: str = ""
    auto_rule_applied: str = ""
    # V1.4 单文件修正：手动修正信息（仅在当前计划生效；不写回配置）
    is_manual_overridden: bool = False
    override_note: str = ""      # 如：用户手动把课程改成"Python 进阶"
    # 图片文字：None 表示这次没有识别；空字符串表示识别过但没有文字
    ocr_text: Optional[str] = None
    ocr_error: str = ""
    # 阶段 1：正文与目录上下文（仅内存字段，不写 SQLite）
    content_text: str = ""          # .txt/.md 正文片段（最多 4096 字节）
    content_error: str = ""         # 未支持 / 读取失败 / 解码说明
    content_source: str = ""        # 正文 / 图片文字 / 路径 / AI / 空
    path_evidence: str = ""         # 用户可见的目录上下文说明
    decision_evidence: str = ""     # 当前决定实际依据（路径/长期规则/正文）
    ambiguity: Optional[dict] = None  # 会改变落点的歧义（候选与原因）
    user_resolved: bool = False     # 用户已在预览里改选
    skipped: bool = False           # 用户已在预览里跳过，保持原位
    # 整包归档才为真。手动保护是 keep，不是整包。
    is_package: bool = False
    # file：移动一个文件。package：整包归档。keep：保护后保持原位。
    action_kind: str = "file"

    @property
    def has_duplicates(self) -> bool:
        return self.dup_count > 1

    @property
    def target_display(self) -> str:
        return os.path.join(self.target_dir_rel, self.target_filename)


# ======================== 固定计划 ========================

@dataclass
class OrganizePlan:
    """一次固定的整理计划。"""
    root: str                              # 扫描根目录
    mode: str                              # 分类模式
    rules: List[CourseRule]                # 使用的规则
    items: List[PlanItem] = field(default_factory=list)
    # V0.4 新增：重复组信息
    dup_groups: dict = field(default_factory=dict)  # group_id → [rel_path, ...]
    dup_total_files: int = 0                          # 进入重复组的文件总数
    # V1.3：本计划实际使用的分类配置快照（推荐模式）；其他模式为空字典
    config_snapshot: dict = field(default_factory=dict)
    # 试运行/预览未计算 SHA-256 时为 False，界面必须明确标注
    duplicates_computed: bool = True
    # 规则和 OCR 之后的 AI 补充分类说明；空字符串表示这次没有问 AI
    ai_note: str = ""
    # 阶段 1：AI 返回但不能进入可执行批次的原因（仅内存字段）
    ai_rejections: List[dict] = field(default_factory=list)
    # 阶段 4：本轮复用了多少缓存 / 实际计算了多少指纹与正文
    cache_stats: dict = field(default_factory=dict)
    # 第二批：整理到已有文件夹时的目标根。空串=单根（目标就在 root 下）。
    target_root: str = ""
    # 第二批：目标下本次会新建的目录（相对 target_root；确认前给用户看）
    created_dirs: List[str] = field(default_factory=list)

    # ---- 汇总 ----
    @property
    def total(self) -> int:
        return len(self.items)

    @property
    def selected_count(self) -> int:
        return sum(1 for i in self.items if i.selected)

    @property
    def conflict_count(self) -> int:
        return sum(1 for i in self.items if i.conflict_with_existing)

    def summary(self) -> str:
        parts = [f"计划 {self.total} 个文件，已选 {self.selected_count}"]
        if self.conflict_count:
            parts.append(f"目标冲突 {self.conflict_count}")
        # 按课程/类型汇总
        if self.mode == MODE_BY_COURSE_THEN_TYPE:
            courses = {}
            for i in self.items:
                courses[i.course] = courses.get(i.course, 0) + 1
            parts.append("课程分布：" + "，".join(f"{k} {v}" for k, v in courses.items()))
        else:
            types = {}
            for i in self.items:
                types[i.file_type] = types.get(i.file_type, 0) + 1
            parts.append("类型分布：" + "，".join(f"{k} {v}" for k, v in types.items()))
        return " | ".join(parts)


# ======================== 计划生成核心 ========================

def _match_course(filename: str, rules: List[CourseRule],
                  extra_text: str = "",
                  extra_source: str = "image") -> Tuple[str, Optional[int], str]:
    """
    根据文件名匹配第一条命中的课程规则。文件名都未命中时，再看正文/图片文字。

    返回：(课程名, 规则序号, 规则描述)
    - 未命中时：("未分类课程", None, "未匹配任何规则")
    """
    fn_lower = filename.lower()
    extra_lower = (extra_text or "").lower()
    # 按 order 排序，保证显示顺序即优先级顺序
    sorted_rules = sorted(rules, key=lambda r: r.order)
    extra_hit = None
    for rule in sorted_rules:
        if rule.matches(fn_lower):
            return rule.course_name, rule.order, rule.describe()
        if extra_hit is None and extra_lower and rule.matches(extra_lower):
            extra_hit = rule
    if extra_hit is not None:
        label = "图片文字" if extra_source == "image" else "正文"
        return (extra_hit.course_name, extra_hit.order,
                extra_hit.describe() + f"（{label}）")
    return DEFAULT_UNCLASSIFIED, None, "未匹配任何规则"


def _sanitize_component(name: str) -> str:
    """清理目录/文件名中的非法字符（跨平台，与配置校验保持同一规则）。"""
    return sanitize_component_name(name)


def _build_target_dir(mode: str, course: str, file_type: str) -> str:
    """
    根据模式构造目标目录的**相对路径**（相对于 root）。
    固定以 TARGET_ROOT = "_已整理" 开头。
    """
    if mode == MODE_BY_TYPE:
        return f"{TARGET_ROOT}/{_sanitize_component(file_type)}".replace("/", os.sep)
    elif mode == MODE_BY_COURSE_THEN_TYPE:
        return (f"{TARGET_ROOT}/{_sanitize_component(course)}/"
                f"{_sanitize_component(file_type)}").replace("/", os.sep)
    else:
        raise ValueError(f"未知模式: {mode}")


def assign_unique_targets(items: List[PlanItem], root: str) -> None:
    """给整批条目分配唯一目标文件名（稳定、可重复、大小写归一）。

    S2-19：Windows 上路径大小写不敏感，两个只差大小写的目标算同一个，
           必须让其中一个改名，否则执行时第二条会被跳过。
    S2-23：分配结果是「目录 + 原文件名 + 源路径」的纯函数，
           与条目顺序、是否刚被手动修正无关——重复生成预览不会把
           (1)(2) 换来换去，改无关的一行也不会连累其他文件。

    分配顺序：手动修正的条目优先保住自己想要的目录，其余按
    (normcase 目标目录, normcase 原文件名, normcase 源路径) 排序，
    因此同一批文件、同一顺序，结果完全一致。
    """
    root_abs = os.path.abspath(root)

    def wanted_dir(item: PlanItem) -> str:
        return os.path.normcase(item.target_dir_rel)

    order = sorted(
        items,
        key=lambda it: (
            0 if getattr(it, "is_manual_overridden", False) else 1,
            wanted_dir(it),
            os.path.normcase(it.file.filename),
            os.path.normcase(it.file.rel_path),
        ),
    )

    taken: set[str] = set()
    for item in items:
        item.conflict_with_existing = False

    for item in order:
        if getattr(item, "action_kind", "") == "keep":
            item.target_filename = item.file.filename
            item.target_dir_rel = os.path.dirname(item.file.rel_path)
            item.target_rel_path = item.file.rel_path
            item.conflict_with_existing = False
            taken.add(os.path.normcase(item.file.rel_path))
            continue
        base_name = item.file.filename
        # 文件夹名里的点不是扩展名，避免把「项目.v2」收成「项目 (1).v2」。
        if getattr(item, "is_package", False):
            stem, ext = base_name, ""
        else:
            stem, ext = os.path.splitext(base_name)
        candidate = base_name
        counter = 1
        while True:
            rel = os.path.join(item.target_dir_rel, candidate)
            key = os.path.normcase(rel)
            on_disk = os.path.exists(os.path.join(root_abs, rel))
            if key not in taken and not on_disk:
                break
            if on_disk:
                item.conflict_with_existing = True
            candidate = f"{stem} ({counter}){ext}"
            counter += 1
        taken.add(os.path.normcase(
            os.path.join(item.target_dir_rel, candidate)))
        item.target_filename = candidate
        item.target_rel_path = os.path.join(item.target_dir_rel, candidate)


def _assign_unique_names(
    items_so_far: List[PlanItem],
    root: str,
    new_item: PlanItem,
) -> PlanItem:
    """
    为 new_item 分配唯一的 target_filename。

    冲突来源：
    1. 同一目标目录下，本批次已有文件占用此名称
    2. 磁盘上已存在的文件（包括 V0.1 扫描到的本批次文件之外的，但
       注意 scanner 已跳过 _已整理/ 目录，所以磁盘检查只需要对非
       计划来源的目标文件做）

    分配策略：首选原名 → 冲突则加 " (1)" → " (2)" ...
    返回已修改好 target_filename 和 target_rel_path 的 PlanItem。
    """
    # 收集已占用名称（本批次）
    used_in_plan = {
        os.path.join(i.target_dir_rel, i.target_filename)
        for i in items_so_far
    }

    # 收集磁盘上已存在的目标路径（只针对非 _已整理 目录中可能已有的
    # 同名目标——实际上 V0.1  scanner 已跳过 _已整理，所以这一步很重要）
    disk_exists = lambda rel: os.path.exists(os.path.join(root, rel))

    base_name = new_item.target_filename  # 完整文件名，如 "实验报告.docx"
    name_no_ext, ext = os.path.splitext(base_name)

    candidate = base_name
    counter = 1
    # 循环直到找到可用名
    while True:
        cand_rel = os.path.join(new_item.target_dir_rel, candidate)
        already_in_plan = cand_rel in used_in_plan
        already_on_disk = disk_exists(cand_rel)
        if not already_in_plan and not already_on_disk:
            break
        if already_on_disk and not already_in_plan:
            new_item.conflict_with_existing = True
        # 生成下一个候选
        candidate = f"{name_no_ext} ({counter}){ext}"
        counter += 1

    new_item.target_filename = candidate
    new_item.target_rel_path = os.path.join(new_item.target_dir_rel, candidate)
    return new_item


def detect_duplicates(
    scan_result: ScanResult,
    cancel_event=None,
    progress_cb=None,
    progress_base: int = 0,
    progress_total: int = 0,
    known_sha: Optional[Dict[str, str]] = None,
    stats: Optional[dict] = None,
    byte_cb=None,
) -> Tuple[dict, dict]:
    """
    按 (size, SHA-256) 检测内容重复组。

    算法：先按 size 分桶（快速剪枝），桶内再计算 SHA-256 精确比对。
    同名不同内容 → 不同 size 或不同 SHA → 不会进同组。
    不同名同内容 → 同 size + 同 SHA → 进同组。

    支持 cancel_event 和 progress_cb（供后台线程使用）。

    返回：(dup_groups, file_sha_map)
      - dup_groups: Dict[str, List[str]]   — group_id → 同组文件的 rel_path 列表
      - file_sha_map: Dict[str, str]       — rel_path → sha256（供 executor 复用）
    """
    root = os.path.abspath(scan_result.root)

    # Step 1: 按 size 分桶（快速剪枝——size 不同不可能同内容）
    size_buckets: dict = {}  # size → List[FileEntry]
    for f in scan_result.files:
        size_buckets.setdefault(f.size, []).append(f)

    # Step 2: 对 size >= 2 的桶内算 SHA-256 精确比对
    dup_groups: dict = {}
    file_sha_map: dict = {}
    group_counter = 0

    file_count = len(scan_result.files)
    idx = 0
    known = known_sha or {}
    if stats is not None:
        stats.setdefault("sha_reused", 0)
        stats.setdefault("sha_computed", 0)

    def _sha_for(entry) -> str:
        cached = (known.get(entry.rel_path) or "").strip()
        if cached:
            if stats is not None:
                stats["sha_reused"] += 1
            return cached
        if stats is not None:
            stats["sha_computed"] += 1

        def _on_bytes(done, total, rel=entry.rel_path):
            if byte_cb is not None:
                byte_cb(rel, done, total)

        return sha256_file(
            os.path.join(root, entry.rel_path),
            cancel_event=cancel_event,
            progress_cb=_on_bytes if byte_cb is not None else None,
        ) or ""

    for size, bucket in size_buckets.items():
        if cancel_event and cancel_event.is_set():
            break

        if size == 0 or len(bucket) < 2:
            # 0 字节文件内容都一样，不算内容重复。
            # 只有一个文件的桶也不可能有重复，但仍记录 SHA（executor 用）。
            f = bucket[0]
            if cancel_event and cancel_event.is_set():
                break
            sha = _sha_for(f)
            file_sha_map[f.rel_path] = sha
            idx += 1
            if progress_cb and progress_total > 0:
                progress_cb(progress_base + idx, progress_total, f.rel_path)
            continue

        # 桶内按 SHA-256 分组
        sha_to_files: dict = {}
        for f in bucket:
            if cancel_event and cancel_event.is_set():
                break
            sha = _sha_for(f)
            file_sha_map[f.rel_path] = sha
            sha_to_files.setdefault(sha, []).append(f)
            idx += 1
            if progress_cb and progress_total > 0:
                progress_cb(progress_base + idx, progress_total, f.rel_path)

        # 只保留组内 >= 2 个文件的
        for sha, group in sha_to_files.items():
            if len(group) >= 2:
                group_id = f"g{group_counter + 1}"
                dup_groups[group_id] = [f.rel_path for f in group]
                group_counter += 1

    return dup_groups, file_sha_map


# 没登记的目录名、相机自动编号，不能拿来当“内容重合”的证据。
_NEIGHBOR_GENERIC = {
    "images", "image", "img", "imgs", "pic", "pics", "photo", "photos",
    "picture", "pictures", "screenshot", "screenshots", "scan", "scans",
    "new", "copy", "tmp", "temp", "file", "files", "doc", "docs",
    "图片", "照片", "截图", "图像", "新建文件夹", "未命名", "副本", "其他",
    "下载", "文档", "资料", "附件", "压缩", "备份", "课程", "竞赛", "项目",
    "校园事务", "待定",
    "实验报告", "作业", "笔记", "课件", "习题", "试卷", "答案", "复习",
    "报告", "论文", "期末", "期中", "课程论文",
}
_CJK_RUN = re.compile(r"[\u4e00-\u9fff]{4,12}")
_CAMERA_NAME = re.compile(
    r"^(?:img|dsc|pic|photo|screenshot|image)?[_-]?\d+$", re.IGNORECASE)


def _open_unregistered(item: PlanItem) -> bool:
    """规则没认出来、还停在待定的顶层目录或散落文件。"""
    if item.rule_key != "fallback":
        return False
    text = item.rule_applied or ""
    return text == "顶层散落文件" or text.startswith("未登记顶层目录「")


def _neighbor_stem(filename: str) -> str:
    stem = os.path.splitext(filename)[0].strip().lower()
    stem = re.sub(r"\s+", "", stem)
    if not stem or stem in _NEIGHBOR_GENERIC or _CAMERA_NAME.fullmatch(stem):
        return ""
    cjk = len(re.findall(r"[\u4e00-\u9fff]", stem))
    latin = len(re.findall(r"[a-z0-9]", stem))
    if cjk >= 3 or latin >= 4:
        return stem
    return ""


def _text_has(phrase: str, text_lower: str) -> bool:
    """中文按连续包含；英文按词边界，避免 code 撞上 encoder。"""
    needle = (phrase or "").lower()
    if not needle:
        return False
    if re.search(r"[a-z0-9]", needle) and not re.search(r"[\u4e00-\u9fff]", needle):
        return re.search(
            r"(?<![a-z0-9])" + re.escape(needle) + r"(?![a-z0-9])",
            text_lower,
        ) is not None
    return needle in text_lower


def _map_get(mapping: Optional[Dict[str, str]], rel_path: str) -> Optional[str]:
    """按相对路径取值；兼容 Windows 反斜杠与测试里的正斜杠键。"""
    if not mapping or not rel_path:
        return None
    if rel_path in mapping:
        return mapping[rel_path]
    alt = rel_path.replace("\\", "/")
    if alt in mapping:
        return mapping[alt]
    alt2 = rel_path.replace("/", "\\")
    if alt2 in mapping:
        return mapping[alt2]
    return None


def _format_neighbor_reason(
        prior: str, sample: str, category: str, direction: str,
        semester: str, evidence: List[str], keep_inner: str) -> str:
    """归档盒口吻的沾边依据：可核对、不装作「语义已懂」。"""
    where = direction + (f"/{semester}" if semester else "") + f"/{category}"
    lines = [
        f"{prior}。沾边归类建议（未自动勾选）。",
        f"参照「{sample}」归入{where}。",
    ]
    if evidence:
        lines.append("依据：" + "；".join(evidence) + "。")
    if keep_inner:
        lines.append(f"保留原有「{keep_inner}」子路径，避免整夹无关文件一起挪走。")
    # 保留「重合」字样，兼容既有邻域回归
    if evidence:
        lines.append(f"与旁边的「{sample}」存在可核对重合。")
    return "".join(lines)


def _group_unregistered_with_neighbors(items: List[PlanItem], root: str) -> None:
    """没登记的文件对照旁边已经归好的文件。

    只看文件名、图片文字、对方的类别名，以及可选的拍摄设备/日期软提示。
    对得上同一类，就归进那一类，并留下原来的目录，避免把整夹无关照片
    一起拖走。两边都能对上时不改。EXIF 单独命中不足以归类。
    """
    try:
        from media_hints import capture_hint, is_image_path
    except Exception:  # pragma: no cover - 模块缺失时退回纯文本邻域
        capture_hint = None  # type: ignore
        is_image_path = lambda _p: False  # noqa: E731

    for _ in range(4):
        donors: dict = {}
        for item in items:
            if _open_unregistered(item) or not item.direction or item.direction == "待定":
                continue
            if not item.category:
                continue
            key = (item.direction, item.semester or "", item.category)
            bucket = donors.setdefault(
                key,
                {"stems": set(), "phrases": set(), "sample": "",
                 "media": set()},
            )
            stem = _neighbor_stem(item.file.filename)
            if stem:
                bucket["stems"].add(stem)
            if not bucket["sample"]:
                bucket["sample"] = item.file.filename
            blob = item.file.filename
            if item.ocr_text:
                blob = blob + "\n" + item.ocr_text[:500]
            if item.content_text:
                blob = blob + "\n" + item.content_text[:500]
            if len(bucket["phrases"]) < 80:
                for phrase in _CJK_RUN.findall(blob):
                    if phrase not in _NEIGHBOR_GENERIC:
                        bucket["phrases"].add(phrase)
                    if len(bucket["phrases"]) >= 80:
                        break
            if capture_hint is not None and is_image_path(item.file.abs_path):
                hint = capture_hint(item.file.abs_path)
                if hint.usable:
                    bucket["media"].add((hint.device_key, hint.day_bucket))

        adopted = 0
        for item in items:
            if not _open_unregistered(item):
                continue
            pending_bits = [item.file.filename]
            if item.ocr_text:
                pending_bits.append(item.ocr_text[:2000])
            if item.content_text:
                pending_bits.append(item.content_text[:2000])
            pending_text = "\n".join(pending_bits).lower()
            pending_stem = _neighbor_stem(item.file.filename)
            pending_hint = None
            if capture_hint is not None and is_image_path(item.file.abs_path):
                pending_hint = capture_hint(item.file.abs_path)
            best = None
            best_score = 0
            second = 0
            best_evidence: List[str] = []
            best_sample = ""
            for (direction, semester, category), bucket in donors.items():
                score = 0
                evidence: List[str] = []
                if len(category) >= 2 and _text_has(category, pending_text):
                    score += 3
                    evidence.append(f"出现类别名「{category}」")
                for stem in bucket["stems"]:
                    if _text_has(stem, pending_text) or (
                            pending_stem and (
                                _text_has(pending_stem, stem)
                                or _text_has(stem, pending_stem))):
                        score += 2
                        evidence.append(f"文件名主干「{stem}」重合")
                        break
                if score < 3:
                    for phrase in bucket["phrases"]:
                        if _text_has(phrase, pending_text):
                            score += 2
                            evidence.append(f"正文片段「{phrase}」重合")
                            break
                # 拍摄设备+同日只作软加分，不能单独够门槛
                if (
                    pending_hint is not None
                    and pending_hint.usable
                    and bucket["media"]
                ):
                    key_pair = (pending_hint.device_key, pending_hint.day_bucket)
                    if key_pair in bucket["media"] and (
                            pending_hint.device_key or pending_hint.day_bucket):
                        # 要求设备与日期都对上才 +1，避免「同日所有图」误绑
                        if pending_hint.device_key and pending_hint.day_bucket:
                            score += 1
                            evidence.append(
                                f"同设备同日拍摄（{pending_hint.day_bucket}）")
                if score > best_score:
                    second = best_score
                    best_score = score
                    best = (direction, semester, category)
                    best_evidence = evidence
                    best_sample = bucket["sample"]
                elif score > second:
                    second = score
            if best is None or best_score < 2 or best_score <= second:
                continue
            direction, semester, category = best
            parts = item.file.rel_path.split(os.sep)
            inner = os.sep.join(parts[:-1])
            reason = _format_neighbor_reason(
                item.rule_applied, best_sample, category, direction,
                semester or "", best_evidence, inner)
            item.direction = direction
            item.semester = semester or None
            item.category = category
            item.course = category or direction
            item.inner_path = inner or None
            item.rule_key = f"neighbor:{direction}/{semester}/{category}"
            item.rule_applied = reason
            item.decision_evidence = "；".join(best_evidence) or reason
            item.auto_direction = item.direction
            item.auto_semester = item.semester
            item.auto_category = item.category
            item.auto_inner_path = item.inner_path
            item.auto_rule_key = item.rule_key
            item.auto_rule_applied = reason
            item.selected = False
            target_dir = _build_target_dir_v2(direction, semester, category, item.file_type)
            if inner:
                target_dir = os.path.join(target_dir, inner)
            item.target_dir_rel = target_dir
            item.target_filename = item.file.filename
            item.conflict_with_existing = False
            adopted += 1
        if adopted == 0:
            break


def _candidate(item: PlanItem, direction: str, semester: str,
               category: str, evidence: str) -> dict:
    target = _build_target_dir_v2(direction, semester, category, item.file_type)
    return {
        "direction": direction or "",
        "semester": semester or "",
        "category": category or "",
        "evidence": evidence,
        "target_dir_rel": target,
        "label": (f"{direction}/{category}" if category else direction),
    }


def _detect_ambiguities(items: List[PlanItem], compiled: CompiledConfig) -> None:
    """只标记会改变落点的歧义；唯一规则命中不提问。

    只把「正文实际命中、并且落点和当前决定不同」的候选拿来提问。
    长期规则按精确路径、来源目录或文件名命中时，沿用它已经算出的目标
    和勾选状态，不把规则本身当成正文依据。
    """
    for item in items:
        body = (item.content_text or "").strip()
        if not body:
            continue

        current_key = (
            item.direction or "", item.semester or "", item.category or "")
        body_candidates: List[dict] = []
        seen: set[tuple] = {current_key}
        text = body.lower()
        for rule in (list(compiled.keyword_unmatched)
                     + list(compiled.keyword_subdir)):
            key = (rule.direction or "", item.semester or "",
                   rule.target or "")
            if key in seen:
                continue
            for kw in rule.keywords:
                if keyword_matches(text, kw):
                    seen.add(key)
                    body_candidates.append(
                        _candidate(item, rule.direction, item.semester or "",
                                   rule.target, f"正文关键词「{kw}」"))
                    break

        if not body_candidates:
            # 正文没有指向别处：长期规则/目录已经决定去向，不提问、不取消勾选。
            continue

        current_is_body = item.content_source == "正文"
        current = {
            "direction": item.direction or "",
            "semester": item.semester or "",
            "category": item.category or "",
            "evidence": item.decision_evidence or "目录上下文",
            "target_dir_rel": item.target_dir_rel,
            "label": (f"{item.direction}/{item.category}"
                      if item.category else (item.direction or "待定")),
        }
        item.ambiguity = {
            "reason": ("正文命中多个不同去向" if current_is_body
                       else "目录上下文与正文指向不同去向"),
            "candidates": [current] + body_candidates,
        }
        item.selected = False
        item.rule_applied = (
            item.rule_applied
            + "；存在歧义，默认不勾选，请在预览里改选或跳过")


def resolve_ambiguity(plan: OrganizePlan, source_rel: str,
                      choice_index: int) -> Optional[PlanItem]:
    """用户在预览里改选一个歧义候选；返回被更新的条目。"""
    item = None
    for candidate_item in plan.items:
        if candidate_item.file.rel_path == source_rel:
            item = candidate_item
            break
    if item is None or not item.ambiguity:
        return None
    options = item.ambiguity.get("candidates") or []
    if choice_index < 0 or choice_index >= len(options):
        return None
    chosen = options[choice_index]
    direction = chosen.get("direction") or ""
    semester = chosen.get("semester") or ""
    category = chosen.get("category") or ""
    evidence = chosen.get("evidence") or "用户在预览里改选"
    item.direction = direction or None
    item.semester = semester or None
    item.category = category or None
    item.course = category or direction
    # 直接采用候选上已经写好的完整 target_dir_rel（含长期规则的内部层级），
    # 不再按方向/学期/类别重算，也不清掉内部路径——否则选中候选后落点会缩水。
    chosen_target = chosen.get("target_dir_rel")
    if chosen_target:
        item.target_dir_rel = chosen_target
        item.inner_path = None
    else:
        item.inner_path = None
        item.target_dir_rel = _build_target_dir_v2(
            direction, semester, category, item.file_type)
    item.target_filename = item.file.filename
    item.target_rel_path = os.path.join(
        item.target_dir_rel, item.file.filename)
    item.rule_key = f"ambiguity_choice:{direction}/{category}"
    item.rule_applied = (
        f"用户改选：{evidence} → "
        f"{direction}/{category or '（无类别）'}；依据：{evidence}")
    item.decision_evidence = evidence
    item.content_source = (
        "正文" if "正文" in evidence
        else ("图片文字" if "图片文字" in evidence else "路径"))
    item.is_manual_overridden = False
    item.user_resolved = True
    item.skipped = False
    item.selected = True
    item.ambiguity = None
    assign_unique_targets(plan.items, plan.root)
    return item


def skip_plan_item(plan: OrganizePlan, source_rel: str) -> Optional[PlanItem]:
    """用户跳过歧义：保持原位，不进入执行批次。"""
    for item in plan.items:
        if item.file.rel_path == source_rel:
            item.selected = False
            item.skipped = True
            item.ambiguity = None
            item.rule_applied = (
                item.rule_applied + "；用户跳过：保持原位，不进入本次批次")
            return item
    return None


def _body_keyword_match(compiled: CompiledConfig, body: str):
    """正文命中现有关键词规则时返回 (序号, 规则, 关键词)。

    只在目录/文件名都没有定下分类（fallback）时作为补充，顺序与
    allowed_pairs 一致：先「未匹配任何映射」，再「类别留空的目录」。
    """
    text = (body or "").lower()
    if not text:
        return None
    rules = list(compiled.keyword_unmatched) + list(compiled.keyword_subdir)
    for i, rule in enumerate(rules, 1):
        for kw in rule.keywords:
            if keyword_matches(text, kw):
                return i, rule, kw
    return None


def _path_evidence(rel_path: str, compiled: Optional[CompiledConfig],
                   anchor_index: int) -> str:
    """把用户能看懂的目录上下文写进依据。

    目录类型按现有路径配置判断，不按最终分类方向猜：
    顶层「项目/竞赛/校园事务」目录、学期目录分别标明。
    """
    parts = rel_path.split(os.sep)
    parents = parts[:-1]
    if not parents:
        return "相对路径：根目录散落文件"
    kind = ""
    if compiled is not None:
        top = compiled.top_by_source.get(parents[0].casefold())
        if top is not None:
            kind = f"{top.direction}目录"
        elif any(p.casefold() in compiled.semester_by_source for p in parents):
            kind = "课程目录"
    if anchor_index >= 0 and anchor_index + 1 <= len(parents):
        anchor = os.sep.join(parents[:anchor_index + 1])
        return f"相对路径：{kind or '父目录'}「{anchor}」"
    return f"相对路径：{kind or '父目录'}「{os.sep.join(parents)}」"


def _append_evidence(rule_desc: str, extra_source: str, used_extra: bool,
                     content_error: str, path_evidence: str) -> str:
    bits = []
    if used_extra:
        label = "正文" if extra_source == "body" else "图片文字"
        bits.append(f"依据：{label}片段")
    if path_evidence:
        bits.append(path_evidence)
    if content_error:
        bits.append(f"正文不可用：{content_error}")
    if not bits:
        return rule_desc
    return rule_desc + "；" + "；".join(bits)


_INBOX_DIRS = frozenset({
    "下载", "downloads", "download", "桌面", "desktop",
    "待整理", "inbox", "收件箱",
})


def _prefer_existing_course_directories(items, scan_result, compiled):
    """复用已经存在的唯一课程文件夹，避免同一门课再建一个同名目录。

    只在「第一层范围」下由主界面开启：文件本来就在课程文件夹里时，多一个同名
    目录只会让用户下次找不到。多个同名候选、或候选是项目/受保护目录时一律不动，
    交给用户手动选。
    """
    candidates = {}
    root = os.path.abspath(scan_result.root)
    protected = [os.path.normcase(os.path.realpath(path))
                 for path in (scan_result.protected_roots or {})]

    def allowed(path):
        key = os.path.normcase(os.path.realpath(path))
        return (not any(key == p or key.startswith(p + os.sep) for p in protected)
                and not _looks_like_project_root(path))

    def names(directory):
        try:
            with os.scandir(directory) as entries:
                result = [e.name for e in entries if e.is_dir(follow_symlinks=False)]
        except OSError:
            return []
        _prune_dirnames(ScanResult(root=root), directory, result)
        return result

    def add(name, path, semester=""):
        if allowed(path):
            candidates.setdefault(name.casefold(), []).append((semester, path))

    for name in names(root):
        path = os.path.join(root, name)
        semester_rule = compiled.semester_by_source.get(name.casefold())
        if semester_rule is None:
            add(name, path)
        elif allowed(path):
            for child in names(path):
                add(child, os.path.join(path, child), semester_rule.semester)

    for item in items:
        if (item.direction != "课程" or not item.category or item.ambiguity
                or os.path.dirname(item.file.rel_path)
                or (item.rule_key or "").startswith("long_term:")):
            continue
        matches = candidates.get(item.category.casefold(), [])
        semester = item.semester or ""
        if semester and semester != "未识别学期":
            matches = [(term, path) for term, path in matches if term == semester]
        if len(matches) == 1:
            _, destination = matches[0]
            item.target_dir_rel = os.path.relpath(destination, root)
            item.rule_applied += "；优先使用现有课程文件夹"
            item.auto_rule_applied = item.rule_applied
        elif len(matches) > 1:
            item.selected = False
            item.rule_applied += "；找到多个同名现有目录，默认不移动，请手动选去向"


def _leave_unchecked(rel_path: str, mode: str, target_dir_rel: str) -> bool:
    """按类型、按课程再按类型时，自有文件夹里的文件默认不勾选。

    空间根目录和常见收件箱里的散文件仍默认勾选。推荐模式不走这里，
    它会按原有课程目录归位。已经就在计划目标文件夹里的文件，任何模式都不勾。
    """
    parent = os.path.normpath(os.path.dirname(rel_path or ""))
    if parent == ".":
        parent = ""
    target = os.path.normpath(target_dir_rel or "")
    if parent and parent == target:
        return True
    if mode == MODE_BY_DIRECTION_SEMESTER or not parent:
        return False
    top = parent.split(os.sep)[0].casefold()
    return top not in _INBOX_DIRS


PACKAGE_RULE_KEY = "package"
KEEP_RULE_KEY = "protect:manual"
ACTION_FILE = "file"
ACTION_PACKAGE = "package"
ACTION_KEEP = "keep"


def plan_target_base(plan: OrganizePlan) -> str:
    """计划的落点根：双根计划是 target_root，单根计划就是扫描根。"""
    target = getattr(plan, "target_root", "") or ""
    return os.path.abspath(target) if target else os.path.abspath(plan.root)


def _strip_target_root_prefix(rel_path: str) -> str:
    """去掉分类器为单根计划加的「_已整理」顶层目录。"""
    rel = str(rel_path or "").replace("\\", "/").strip("/")
    parts = [p for p in rel.split("/") if p]
    if parts and parts[0] == TARGET_ROOT:
        parts = parts[1:]
    return "/".join(parts)


def retarget_plan(
    plan: OrganizePlan,
    target_root: str,
    default_keep_conflicts: bool = True,
) -> OrganizePlan:
    """把单根计划改造成「整理到已有目标文件夹」的双根计划。

    - 去掉 `_已整理` 这个只属于「整理到当前文件夹」的顶层；
    - 目标目录里已有同名文件时，按目标磁盘重新分配唯一名；
    - initial 调用（default_keep_conflicts=True）把目标冲突的条目默认改为
      「留在原处」（取消勾选）；后续手动修正触发的重算保留用户勾选。
    - 记录本次会新建的目标目录，供确认框列明。
    """
    base = os.path.abspath(os.path.expanduser(target_root or ""))
    if not base:
        raise ValueError("目标文件夹为空")
    same_as_source = os.path.normcase(os.path.realpath(base)) == os.path.normcase(
        os.path.realpath(plan.root))
    plan.target_root = "" if same_as_source else base
    if not plan.target_root:
        plan.created_dirs = []
        return plan

    for item in plan.items:
        if plan_action_kind(item) == ACTION_KEEP:
            continue
        stripped_dir = _strip_target_root_prefix(item.target_dir_rel).replace(
            "/", os.sep)
        stripped_rel = _strip_target_root_prefix(item.target_rel_path).replace(
            "/", os.sep)
        item.target_dir_rel = os.path.dirname(stripped_rel) if stripped_rel else stripped_dir
        item.target_filename = os.path.basename(stripped_rel) if stripped_rel else item.file.filename
        item.target_rel_path = stripped_rel
        item.conflict_with_existing = False

    assign_unique_targets(plan.items, plan.target_root)

    if default_keep_conflicts:
        for item in plan.items:
            if plan_action_kind(item) == ACTION_KEEP:
                continue
            if not item.conflict_with_existing:
                continue
            if item.is_manual_overridden:
                continue
            item.selected = False
            note = "目标文件夹已有同名文件，默认留在原处"
            applied = item.rule_applied or ""
            if note not in applied:
                item.rule_applied = f"{applied}；{note}" if applied else note

    plan.created_dirs = list_missing_target_dirs(plan)
    return plan


def list_missing_target_dirs(plan: OrganizePlan) -> List[str]:
    """目标根下本次需要新建的目录（相对路径，父目录优先）。"""
    base = plan_target_base(plan)
    missing: List[str] = []
    seen: set = set()
    for item in plan.items:
        if plan_action_kind(item) == ACTION_KEEP:
            continue
        if not item.selected:
            continue
        rel_dir = item.target_dir_rel
        if not rel_dir:
            continue
        parts = [p for p in str(rel_dir).replace("\\", "/").split("/") if p]
        for idx in range(1, len(parts) + 1):
            rel = os.sep.join(parts[:idx])
            key = os.path.normcase(rel)
            if key in seen:
                continue
            seen.add(key)
            if not os.path.isdir(os.path.join(base, rel)):
                missing.append(rel)
    missing.sort(key=lambda r: (r.count(os.sep), os.path.normcase(r)))
    return missing


def plan_action_kind(item) -> str:
    """计划和历史共用的动作类型。规则标识可以改，动作类型不跟着改。"""
    kind = getattr(item, "action_kind", "") or ""
    if kind == ACTION_KEEP:
        return ACTION_KEEP
    if kind == ACTION_PACKAGE or getattr(item, "is_package", False):
        return ACTION_PACKAGE
    return ACTION_FILE


def _path_is_inside(child: str, parent: str) -> bool:
    """child 是否位于 parent 里面（不含两者相同）。"""
    child_key = os.path.normcase(os.path.abspath(child))
    parent_key = os.path.normcase(os.path.abspath(parent))
    return child_key.startswith(parent_key + os.sep)


def outermost_paths(paths: List[str]) -> List[str]:
    """丢掉已经落在另一个路径里面的目录，只留最外层。"""
    ordered = sorted(paths, key=lambda path: (
        os.path.normcase(os.path.abspath(path)).count(os.sep),
        os.path.normcase(os.path.abspath(path)),
    ))
    kept: List[str] = []
    for path in ordered:
        if any(_path_is_inside(path, earlier) for earlier in kept):
            continue
        kept.append(path)
    return kept


def _kind_set(kinds: str) -> set:
    return {part for part in str(kinds).split(",") if part}


def _inside_any(path: str, parents: List[str]) -> bool:
    for parent in parents:
        if os.path.normcase(os.path.abspath(path)) == os.path.normcase(
                os.path.abspath(parent)):
            return True
        if _path_is_inside(path, parent):
            return True
    return False


def _protected_groups(scan_result: ScanResult) -> tuple:
    """分出手动保护和自动识别的目录。默认保护不进入计划。"""
    manual: List[str] = []
    auto: List[str] = []
    if scan_result is None:
        return manual, auto
    for path, kinds in (scan_result.protected_kinds or {}).items():
        kind_set = _kind_set(kinds)
        if "default" in kind_set:
            continue
        if os.path.islink(path) or not os.path.isdir(path):
            continue
        if "manual" in kind_set:
            manual.append(path)
        elif "auto" in kind_set:
            auto.append(path)
    return manual, auto


def _skipped_inside(scan_result: ScanResult, path: str) -> int:
    prefix = os.path.normcase(os.path.abspath(path))
    inside = 0
    for entry in scan_result.skipped or []:
        entry_path = os.path.normcase(os.path.abspath(entry.abs_path))
        if entry_path == prefix or entry_path.startswith(prefix + os.sep):
            inside += 1
    return inside


def _folder_item(scan_result: ScanResult, path: str, *, action_kind: str,
                 selected: bool, rule: str, rule_key: str, target_dir: str,
                 direction: str, file_type: str, size_display: str) -> Optional[PlanItem]:
    root = os.path.abspath(scan_result.root)
    rel = os.path.relpath(path, root)
    if rel.startswith("..") or os.path.isabs(rel):
        return None
    name = os.path.basename(path.rstrip("\\/")) or rel
    target_rel = rel if action_kind == ACTION_KEEP else os.path.join(target_dir, name)
    return PlanItem(
        file=FileEntry(
            abs_path=os.path.abspath(path),
            rel_path=rel,
            filename=name,
            file_type=file_type,
            size=0,
            size_display=size_display,
        ),
        course=direction,
        file_type=file_type,
        rule_applied=rule,
        rule_key=rule_key,
        target_dir_rel=os.path.dirname(rel) if action_kind == ACTION_KEEP else target_dir,
        target_filename=name,
        target_rel_path=target_rel,
        direction=direction,
        category=name,
        selected=selected,
        is_package=action_kind == ACTION_PACKAGE,
        action_kind=action_kind,
    )


def keep_items_for_scan(scan_result: ScanResult) -> List[PlanItem]:
    """手动保护只表示保持原位，不生成移动。"""
    if scan_result is None:
        return []
    manual, _auto = _protected_groups(scan_result)
    items: List[PlanItem] = []
    for path in outermost_paths(manual):
        name = os.path.basename(path.rstrip("\\/")) or os.path.relpath(
            path, scan_result.root)
        inside = _skipped_inside(scan_result, path)
        item = _folder_item(
            scan_result, path,
            action_kind=ACTION_KEEP,
            selected=False,
            rule=(f"手动保护：文件夹「{name}」内部 {inside} 个文件不拆开，"
                   "整个文件夹保持原位"),
            rule_key=KEEP_RULE_KEY,
            target_dir="",
            direction="保护",
            file_type="保护",
            size_display="保持原位",
        )
        if item is not None:
            items.append(item)
    return items


def package_items_for_scan(scan_result: ScanResult) -> List[PlanItem]:
    """自动识别的项目可以整包归档，默认不勾选。

    手动保护过的目录，以及里面含有手动保护的项目，不进入整包。
    嵌套标记只留最外层。归档盒自身的默认保护目录不移动。
    """
    if scan_result is None:
        return []
    manual, auto = _protected_groups(scan_result)
    eligible = []
    for path in auto:
        if _inside_any(path, manual):
            continue
        if any(_path_is_inside(protected, path) for protected in manual):
            continue
        eligible.append(path)
    items: List[PlanItem] = []
    root = os.path.abspath(scan_result.root)
    for path in outermost_paths(eligible):
        rel = os.path.relpath(path, root)
        name = os.path.basename(path.rstrip("\\/")) or rel
        inside = _skipped_inside(scan_result, path)
        target_dir = os.path.join(TARGET_ROOT, "项目")
        already = os.path.normcase(rel) == os.path.normcase(
            os.path.join(target_dir, name))
        rule = (f"整包归档：文件夹「{name}」内部 {inside} 个文件不拆开，"
                "勾选后整个文件夹一起移动")
        if already:
            rule += "；已经在项目文件夹里，保持原位"
        else:
            rule += "；默认不勾选"
        item = _folder_item(
            scan_result, path,
            action_kind=ACTION_PACKAGE,
            selected=False,
            rule=rule,
            rule_key=PACKAGE_RULE_KEY,
            target_dir=target_dir,
            direction="项目",
            file_type="项目",
            size_display="整包",
        )
        if item is not None:
            items.append(item)
    return items


def classify_entries(
    scan_result: ScanResult,
    mode: str,
    rules: List[CourseRule],
    config: Optional[ClassificationConfig] = None,
    cancel_event=None,
    progress_cb=None,
    ocr_texts: Optional[Dict[str, str]] = None,
    ocr_errors: Optional[Dict[str, str]] = None,
    content_texts: Optional[Dict[str, str]] = None,
    content_errors: Optional[Dict[str, str]] = None,
    prefer_existing_directories: bool = False,
) -> Tuple[List[PlanItem], Optional[CompiledConfig]]:
    """按模式与显式配置分类，并构造目标目录（不做 SHA / 重复检测）。

    这是正式计划与规则试运行共用的唯一分类 + 路径构造入口：
    - 推荐模式使用传入的配置（None 时使用内置默认配置）；
    - 按类型 / 按课程再按类型保持原有行为，不受分类配置影响；
    - 每个条目都带 rule_applied（可读依据）与 rule_key（稳定规则标识）；
    - 零副作用：只读磁盘判断同名冲突，不创建任何文件或目录。
    """
    if mode not in ALL_MODES:
        raise ValueError(f"未知分类模式: {mode}")

    root = os.path.abspath(scan_result.root)
    sorted_rules = sorted(rules, key=lambda r: r.order) if rules else []
    compiled = (compile_config(config)
                if mode == MODE_BY_DIRECTION_SEMESTER else None)

    items: List[PlanItem] = []
    total = len(scan_result.files)

    # 源文件已在 scanner.py 中按 rel_path 排序，天然稳定
    for idx, fentry in enumerate(scan_result.files):
        if cancel_event and cancel_event.is_set():
            break
        if progress_cb is not None:
            progress_cb(idx + 1, total, f"生成预览 {fentry.filename}")

        extra = ""
        extra_source = "image"
        body = ""
        if content_texts:
            body = (_map_get(content_texts, fentry.rel_path) or "").strip()
        if body:
            extra = body[:4096]
            extra_source = "body"
        else:
            ocr_hit = _map_get(ocr_texts, fentry.rel_path) if ocr_texts else None
            if ocr_hit is not None:
                extra = (ocr_hit or "").strip()[:8000]

        if mode == MODE_BY_COURSE_THEN_TYPE:
            course, rule_idx, rule_desc = _match_course(
                fentry.filename, sorted_rules, extra, extra_source)
            rule_key = f"course_rule:{rule_idx}" if rule_idx is not None \
                else "course_rule:unmatched"
            direction = semester = category = inner_path = ""
            anchor_index = -1
        elif mode == MODE_BY_DIRECTION_SEMESTER:
            match = classify_context(fentry.rel_path, compiled, extra,
                                     extra_source=extra_source)
            direction, semester, category = (
                match.direction, match.semester, match.category)
            anchor_index, rule_desc, rule_key = (
                match.anchor_index, match.rule_desc, match.rule_key)
            # 阶段 1：目录和文件名都没定下来时，正文命中现有关键词规则就采用。
            if extra_source == "body" and rule_key == "fallback":
                hit = _body_keyword_match(compiled, body)
                if hit is not None:
                    _i, kw_rule, kw = hit
                    direction = kw_rule.direction
                    category = kw_rule.target
                    semester = semester or ""
                    anchor_index = match.anchor_index
                    rule_desc = (
                        f"正文关键词「{kw}」→ {direction}/{category}")
                    rule_key = f"content_keyword:{_i}:{kw}"
            # PlanItem.course 用 category 填充，保持旧字段兼容
            course = category or direction
            rule_idx = None
            # anchor_index 指向最后一个已确定类别的目录节点。
            # inner_path = 锚点之后、文件名之前的所有目录层级；文件名不在其中。
            parts = fentry.rel_path.split(os.sep)
            if match.fixed_inner is not None:
                inner_path = match.fixed_inner
            elif anchor_index >= 0 and anchor_index + 1 < len(parts) - 1:
                inner_path = os.sep.join(parts[anchor_index + 1:-1])
            elif (anchor_index < 0 and rule_key == "fallback"
                  and len(parts) >= 3):
                # S4 / planner F-13：未登记的顶层目录不要把整棵子树压平。
                # 类别已经用顶层目录名，保留其内部的相对路径。
                inner_path = os.sep.join(parts[1:-1])
            else:
                inner_path = ""

            # ---- V1.5：长期修正规则覆盖原有映射 ----
            # 优先级：当前计划的临时手动修正（在 plan_patch 里做，晚于本函数）
            #         > 已启用的长期规则（按配置顺序取第一条）
            #         > 上述原有推荐模式分类
            lt_match = match_long_term_rule(
                fentry.rel_path, compiled, extra, extra_source=extra_source)
            if lt_match is not None:
                lt_rule = lt_match.rule
                direction = lt_rule.direction
                semester = lt_rule.semester or ""
                category = lt_rule.category or ""
                if lt_rule.inner_mode == INNER_KEEP:
                    pass  # 保留上面按原锚点算出的内部路径
                elif lt_rule.inner_mode == INNER_CLEAR:
                    inner_path = ""
                else:
                    segs = [p for p in lt_rule.inner_path.replace("\\", "/")
                            .split("/") if p]
                    inner_path = os.sep.join(segs)
                course = category or direction
                rule_desc = (
                    f"长期规则「{lt_rule.name}」：{lt_match.evidence} → "
                    f"{direction}/{category or '（无类别）'}")
                rule_key = f"long_term:{lt_rule.rule_id}"
                decision_evidence = (
                    f"长期规则「{lt_rule.name}」：{lt_match.evidence}")
        else:
            course = ""
            rule_idx = None
            rule_desc = "按类型模式"
            rule_key = "by_type"
            direction = semester = category = inner_path = ""
            anchor_index = -1

        ftype = fentry.file_type
        if mode == MODE_BY_DIRECTION_SEMESTER:
            target_dir = _build_target_dir_v2(direction, semester, category, ftype)
            if inner_path:
                # S4 / planner F-05：内部路径逐段 sanitize，非法字符不再把整批拖垮
                segs = [_sanitize_component(p)
                        for p in inner_path.replace("\\", "/").split("/") if p]
                if segs:
                    target_dir = os.path.join(target_dir, *segs)
        else:
            target_dir = _build_target_dir(mode, course, ftype)

        content_error = ""
        if content_errors:
            content_error = (content_errors.get(fentry.rel_path) or "").strip()
        used_extra = (
            (extra_source == "body"
             and ("（正文）" in rule_desc
                  or "正文关键词" in rule_desc
                  or rule_key.startswith("content_keyword:")))
            or (extra_source == "image"
                and ("（图片文字）" in rule_desc
                     or "图片文字关键词" in rule_desc))
        )
        if rule_key.startswith("long_term:"):
            pass  # decision_evidence 已在长期规则命中时写入
        elif used_extra:
            decision_evidence = (
                "正文" if extra_source == "body" else "图片文字")
        elif rule_key != "fallback":
            decision_evidence = "目录上下文"
        else:
            decision_evidence = ""
        if used_extra:
            content_source = (
                "正文" if extra_source == "body" else "图片文字")
        elif rule_key != "fallback":
            content_source = "路径"
        else:
            content_source = ""
        path_evidence = _path_evidence(
            fentry.rel_path, compiled, anchor_index)
        rule_desc = _append_evidence(
            rule_desc, extra_source, used_extra, content_error, path_evidence)

        item = PlanItem(
            file=fentry,
            course=course,
            file_type=ftype,
            rule_applied=rule_desc,
            rule_index=rule_idx,
            target_dir_rel=target_dir,
            target_filename=fentry.filename,
            target_rel_path=os.path.join(target_dir, fentry.filename),
            conflict_with_existing=False,
            direction=direction or None,
            semester=semester or None,
            category=category or None,
            inner_path=inner_path or None,
            rule_key=rule_key,
            auto_direction=direction or None,
            auto_semester=semester or None,
            auto_category=category or None,
            auto_inner_path=inner_path or None,
            auto_rule_key=rule_key,
            auto_rule_applied=rule_desc,
            content_text=body,
            content_error=content_error,
            content_source=content_source,
            path_evidence=path_evidence,
            decision_evidence=decision_evidence,
        )
        if ocr_texts is not None:
            ocr_val = _map_get(ocr_texts, fentry.rel_path)
            if ocr_val is not None:
                item.ocr_text = ocr_val or ""
        if ocr_errors:
            err_val = _map_get(ocr_errors, fentry.rel_path)
            if err_val is not None:
                item.ocr_error = err_val or ""
        items.append(item)

        if progress_cb and total > 0:
            progress_cb(idx + 1, total, fentry.rel_path)

    if (mode == MODE_BY_DIRECTION_SEMESTER and compiled is not None
            and not (cancel_event and cancel_event.is_set())):
        _group_unregistered_with_neighbors(items, root)
        _detect_ambiguities(items, compiled)
        if prefer_existing_directories:
            _prefer_existing_course_directories(items, scan_result, compiled)

    # 手动保护保持原位。自动识别的项目另成不勾选的整包建议。
    items.extend(keep_items_for_scan(scan_result))
    items.extend(package_items_for_scan(scan_result))

    # 全部分类/归组完成后再统一分配唯一名（稳定、大小写归一，见函数说明）
    assign_unique_targets(items, root)

    for item in items:
        if plan_action_kind(item) in (ACTION_KEEP, ACTION_PACKAGE):
            continue
        # 已经放在自有文件夹里的文件，不要在「按类型」里默认勾走。
        # 推荐模式仍默认勾选：它会按原有课程目录归位，而不是拆成类型文件夹。
        if _leave_unchecked(item.file.rel_path, mode, item.target_dir_rel):
            item.selected = False
            note = "已在自有文件夹中，默认不移动"
            applied = item.rule_applied or ""
            if note not in applied:
                item.rule_applied = f"{applied}；{note}" if applied else note

    if mode == MODE_BY_DIRECTION_SEMESTER:
        for item in items:
            # 待定项默认不勾选。邻居只是建议，同样不自动勾选。
            if item.rule_key.startswith("neighbor:"):
                item.selected = False
            elif (item.rule_key == "fallback"
                    and (item.direction or "") == PENDING_DIRECTION):
                item.selected = False

    return items, compiled


def ocr_maps_from_plan(plan: Optional["OrganizePlan"]):
    """从已生成的计划里取出图片文字，供试运行复用，避免再读一遍图片。"""
    if plan is None:
        return None, None
    texts: Dict[str, str] = {}
    errors: Dict[str, str] = {}
    used = False
    for item in plan.items:
        if item.ocr_text is not None:
            texts[item.file.rel_path] = item.ocr_text
            used = True
        if item.ocr_error:
            errors[item.file.rel_path] = item.ocr_error
            used = True
    if not used:
        return None, None
    return texts, errors


def build_plan(
    scan_result: ScanResult,
    mode: str,
    rules: List[CourseRule],
    config: Optional[ClassificationConfig] = None,
    compute_duplicates: bool = True,
    cancel_event=None,
    progress_cb=None,
    ocr_texts: Optional[Dict[str, str]] = None,
    ocr_errors: Optional[Dict[str, str]] = None,
    content_texts: Optional[Dict[str, str]] = None,
    content_errors: Optional[Dict[str, str]] = None,
    known_sha: Optional[Dict[str, str]] = None,
    cache_stats: Optional[dict] = None,
    stage_cb=None,
    byte_cb=None,
    prefer_existing_directories: bool = False,
) -> OrganizePlan:
    """构造计划。compute_duplicates=False 时跳过 SHA-256（试运行/影响预览用）。

    正式计划与试运行共用 classify_entries，因此同一批输入、同一配置下
    分类与目标路径构造完全一致；差异只在于试运行不读取文件内容。
    """
    if mode not in ALL_MODES:
        raise ValueError(f"未知分类模式: {mode}")

    root = os.path.abspath(scan_result.root)
    sorted_rules = sorted(rules, key=lambda r: r.order) if rules else []

    dup_groups: dict = {}
    file_sha_map: dict = {}
    stats = cache_stats if cache_stats is not None else {}
    if compute_duplicates:
        if stage_cb is not None:
            stage_cb("计算指纹")
        dup_groups, file_sha_map = detect_duplicates(
            scan_result, cancel_event=cancel_event, progress_cb=progress_cb,
            progress_base=0, progress_total=len(scan_result.files),
            known_sha=known_sha, stats=stats, byte_cb=byte_cb,
        )
        if cancel_event and cancel_event.is_set():
            return OrganizePlan(
                root=root, mode=mode, rules=sorted_rules,
                dup_groups=dup_groups,
                dup_total_files=sum(len(v) for v in dup_groups.values()),
                config_snapshot=(compile_config(config).snapshot
                                 if mode == MODE_BY_DIRECTION_SEMESTER else {}),
                duplicates_computed=True,
                cache_stats=dict(stats),
            )

    if stage_cb is not None:
        stage_cb("生成预览")
    items, compiled = classify_entries(
        scan_result, mode, rules, config=config,
        cancel_event=cancel_event,
        progress_cb=progress_cb,
        ocr_texts=ocr_texts, ocr_errors=ocr_errors,
        content_texts=content_texts, content_errors=content_errors,
        prefer_existing_directories=prefer_existing_directories,
    )

    rel_to_group: dict = {}
    for gid, paths in dup_groups.items():
        for p in paths:
            rel_to_group[p] = (gid, len(paths))

    for item in items:
        gid, gsize = rel_to_group.get(item.file.rel_path, (None, 1))
        item.dup_group_id = gid
        item.dup_count = gsize
        item.source_sha256 = file_sha_map.get(item.file.rel_path, "")

    return OrganizePlan(
        root=root, mode=mode, rules=sorted_rules, items=items,
        dup_groups=dup_groups,
        dup_total_files=sum(len(v) for v in dup_groups.values()),
        config_snapshot=(compiled.snapshot if compiled is not None else {}),
        duplicates_computed=compute_duplicates,
        cache_stats=dict(stats),
    )


def generate_plan(
    scan_result: ScanResult,
    mode: str,
    rules: List[CourseRule],
    cancel_event=None,
    progress_cb=None,
    config: Optional[ClassificationConfig] = None,
    ocr_texts: Optional[Dict[str, str]] = None,
    ocr_errors: Optional[Dict[str, str]] = None,
    content_texts: Optional[Dict[str, str]] = None,
    content_errors: Optional[Dict[str, str]] = None,
    known_sha: Optional[Dict[str, str]] = None,
    cache_stats: Optional[dict] = None,
    stage_cb=None,
    byte_cb=None,
    prefer_existing_directories: bool = False,
) -> OrganizePlan:
    """生成正式计划（含 SHA-256 与内容重复检测）。

    config 只影响推荐模式（MODE_BY_DIRECTION_SEMESTER）；为 None 时使用
    内置默认配置，保证无自定义配置时与 V1.1/V1.2 行为一致。
    取消后可能返回半成品 plan，调用方需检查 cancel_event 决定是否接受。
    """
    return build_plan(
        scan_result, mode, rules, config=config, compute_duplicates=True,
        cancel_event=cancel_event, progress_cb=progress_cb,
        ocr_texts=ocr_texts, ocr_errors=ocr_errors,
        content_texts=content_texts, content_errors=content_errors,
        known_sha=known_sha, cache_stats=cache_stats, stage_cb=stage_cb,
        byte_cb=byte_cb,
        prefer_existing_directories=prefer_existing_directories,
    )


# ======================== 解析课程规则文本 ========================

def parse_rules_text(text: str) -> List[CourseRule]:
    """
    从用户输入文本解析课程规则。

    支持格式（每行一条）：
      高数,高等数学 → 高等数学
      AIGC;生成式人工智能 → AIGC
      高数/高等数学/calculus → 高等数学

    分隔符支持 ,  ;  /  |  和中文逗号。
    → 前后可有空格。按出现顺序确定优先级。
    """
    rules: List[CourseRule] = []
    sep_pattern = ",;，/|"

    for lineno, raw in enumerate(text.splitlines(), start=1):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue

        if "→" in line:
            parts = line.split("→", 1)
        elif "->" in line:
            parts = line.split("->", 1)
        else:
            continue

        keywords_str = parts[0].strip()
        course_name = parts[1].strip()

        # 分割关键词
        keywords = []
        # 依次尝试每种分隔符
        for sep in [",", ";", "，", "/", "|"]:
            if sep in keywords_str:
                keywords = [k.strip() for k in keywords_str.split(sep) if k.strip()]
                break
        if not keywords:
            keywords = [keywords_str.strip()]

        if not course_name or not keywords:
            continue

        rules.append(CourseRule(keywords=keywords, course_name=course_name, order=lineno))

    return rules


def rules_to_text(rules: List[CourseRule]) -> str:
    """将课程规则列表转回用户可编辑的文本。"""
    sorted_rules = sorted(rules, key=lambda r: r.order)
    lines = []
    for r in sorted_rules:
        lines.append(f"{','.join(r.keywords)} → {r.course_name}")
    return "\n".join(lines)


# ======================== V1.1 上下文分类（方向/学期/类别） ========================
# 默认映射已迁移到 classification_config.py；这里保留同名常量作为兼容别名，
# 内容与原 V1.1 定义一致，任何配置都不修改这些全局默认对象。

def _match_by_context(
    rel_path: str,
    semester_map: Optional[dict] = None,
    top_direction: Optional[dict] = None,
    semester_dirs: Optional[dict] = None,
    keyword_course: Optional[List[Tuple[str, str]]] = None,
) -> Tuple[str, str, str, int, str]:
    """兼容旧接口：返回 (方向, 学期, 类别, 锚点索引, 规则描述)。

    V1.3 起推荐模式的实际分类统一走 classify_entries + 显式配置；
    本函数仅为旧调用/旧测试保留，显式传入映射时会临时构造一份配置，
    不修改任何全局默认对象。
    """
    from classification_config import (
        ClassificationConfig, GenericDirRule, KeywordRule, SemesterDirRule,
        SemesterRule, TopDirectionRule, SCOPE_PATH, TRIGGER_SUBDIR,
        compile_config,
    )

    if (semester_map is None and top_direction is None
            and semester_dirs is None and keyword_course is None):
        cfg = default_config()
    else:
        cfg = ClassificationConfig(
            semester_rules=[
                SemesterRule(source=k, semester=v)
                for k, v in (semester_map or DEFAULT_SEMESTER_MAP).items()
            ],
            top_direction_rules=[
                TopDirectionRule(source=k, direction=v)
                for k, v in (top_direction or DEFAULT_TOP_DIRECTION).items()
            ],
            semester_dir_rules=[
                SemesterDirRule(
                    semester=sem, source=src, direction=direction,
                    category=category or "",
                )
                for sem, table in (semester_dirs or DEFAULT_SEMESTER_DIRS).items()
                for src, (direction, category) in table.items()
            ],
            generic_dir_rules=[
                GenericDirRule(prefix=p, direction=d, category=c)
                for p, d, c in DEFAULT_GENERIC_DIR
            ],
            keyword_rules=[
                KeywordRule(keywords=[kw], target=course, scope=SCOPE_PATH,
                            trigger=TRIGGER_SUBDIR)
                for kw, course in (keyword_course or DEFAULT_KEYWORD_TO_COURSE)
            ],
        )
    m = classify_context(rel_path, compile_config(cfg))
    return m.direction, m.semester, m.category, m.anchor_index, m.rule_desc


def _build_target_dir_v2(
    direction: str,
    semester: str,
    category: str,
    file_type: str,
    inner_path: str = "",
) -> str:
    """MODE_BY_DIRECTION_SEMESTER 下的目标目录构造。

    规则：
      - 课程 → _已整理/课程/{学期}/{类别}/{类型}/
      - 竞赛 → _已整理/竞赛/{类别}/
      - 项目 → _已整理/项目/{类别}/
      - 校园事务 → _已整理/校园事务/{类别}/{类型}/
      - 待定 → _已整理/待定/（category 为空时，顶层散落文件直接拼文件名到这里）
               _已整理/待定/{类别}/（category 不为空时，未登记目录等场景）
    inner_path 会在调用方拼接时附加到类型目录之后，这里不处理。
    """
    s = _sanitize_component
    cat = s(category) if category else ""

    if direction == "课程":
        # S4 / planner F-15：类别为空时用「未分类课程」兜底，绝不出现 //
        cat = cat or s(DEFAULT_UNCLASSIFIED)
        base = f"{TARGET_ROOT}/{s('课程')}/{s(semester or '未识别学期')}/{cat}/{s(file_type)}"
    elif direction == "竞赛":
        base = f"{TARGET_ROOT}/{s('竞赛')}/{cat}" if cat else f"{TARGET_ROOT}/{s('竞赛')}"
    elif direction == "项目":
        base = f"{TARGET_ROOT}/{s('项目')}/{cat}" if cat else f"{TARGET_ROOT}/{s('项目')}"
    elif direction == "校园事务":
        base = f"{TARGET_ROOT}/{s('校园事务')}/{cat}/{s(file_type)}" if cat else f"{TARGET_ROOT}/{s('校园事务')}/{s(file_type)}"
    else:
        # 待定 — category 为空时直接到 _已整理/待定/，给顶层散落文件留位置
        base = f"{TARGET_ROOT}/{s('待定')}/{cat}" if cat else f"{TARGET_ROOT}/{s('待定')}"

    # S4 / planner F-25：目标路径统一使用一种分隔符
    return base.replace("/", os.sep)
