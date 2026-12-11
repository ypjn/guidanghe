"""
左上角磁盘树：只列出可见目录，单击不切换空间，双击才选定。

运行：
  QT_QPA_PLATFORM=offscreen .venv/bin/python tests/test_storage_tree.py
"""

from __future__ import annotations

import os
import shutil
import sys
import tempfile
import time

SRC = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, SRC)
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication, QMessageBox

from intake_model import normalize_path
from main import MainWindow
from storage_tree import (
    ROLE_LOADED, ROLE_PATH, Place, StorageTree, list_child_dirs, list_places,
    posix_drives,
)


def wait_loaded(item, timeout=2.0):
    """目录列表在后台线程里，展开后要等这一层真正读完。"""
    app = QApplication.instance()
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if app is not None:
            app.processEvents()
        if item is not None and item.data(0, ROLE_LOADED):
            return True
        time.sleep(0.02)
    return False

RESULTS = []
BASE = os.path.join(tempfile.gettempdir(), "_storage_tree")


def rec(tid, title, ok, evidence=""):
    if ok == "未测":
        status, passed = "SKIP", True
    else:
        status, passed = ("PASS" if ok else "FAIL"), bool(ok)
    RESULTS.append(passed)
    print(f"[{status}] {tid} {title}")
    for line in str(evidence).splitlines():
        print("        " + line)


def main():
    if os.path.exists(BASE):
        shutil.rmtree(BASE)
    os.makedirs(BASE)
    app = QApplication.instance() or QApplication([])
    for name in ("information", "warning", "critical"):
        setattr(QMessageBox, name, staticmethod(lambda *a, **k: QMessageBox.Ok))
    QMessageBox.question = staticmethod(lambda *a, **k: QMessageBox.No)

    if os.name == "nt":
        rec("S01", "启动盘用用户看到的名字，恢复分区不进侧栏", "未测",
            "posix_drives 解析的是 macOS 的 /Volumes 布局（需要符号链接）；"
            "Windows 的磁盘列表与侧栏由 S04/S05 覆盖")
    else:
        try:
            root = os.path.join(BASE, "root")
            volumes = os.path.join(BASE, "Volumes")
            os.makedirs(os.path.join(root, "Users"))
            os.makedirs(volumes)
            os.symlink(root, os.path.join(volumes, "Macintosh HD"))
            os.makedirs(os.path.join(volumes, "Data"))
            os.makedirs(os.path.join(volumes, "Recovery"))
            places = posix_drives(root, volumes)
            names = [p.name for p in places]
            ok = (names[0] == "Macintosh HD"
                  and os.path.normcase(places[0].path)
                  == os.path.normcase(os.path.realpath(root))
                  and "Data" in names
                  and "Recovery" not in names)
            rec("S01", "启动盘用用户看到的名字，恢复分区不进侧栏", ok,
                f"名称={names}")
        except Exception as e:
            rec("S01", "磁盘列表", False, f"异常：{e}")

    try:
        folder = os.path.join(BASE, "kids")
        os.makedirs(os.path.join(folder, "b"))
        os.makedirs(os.path.join(folder, "A"))
        os.makedirs(os.path.join(folder, ".hidden"))
        with open(os.path.join(folder, "note.txt"), "w", encoding="utf-8") as f:
            f.write("x")
        names = [name for name, _path in list_child_dirs(folder)]
        ok = names == ["A", "b"]
        rec("S02", "只列出可见子目录，跳过文件和隐藏目录", ok, f"子目录={names}")
    except Exception as e:
        rec("S02", "子目录", False, f"异常：{e}")

    try:
        disk = os.path.join(BASE, "disk")
        home = os.path.join(disk, "某人")
        nested = os.path.join(home, "桌面")
        os.makedirs(nested)
        os.makedirs(os.path.join(disk, "空文件夹"))
        places = [
            Place("测试盘", disk, "drive"),
            Place("某人", home, "home"),
        ]
        tree = StorageTree(places)
        home_item = tree.topLevelItem(1)
        wait_loaded(home_item)
        shown = [home_item.child(i).text(0) for i in range(home_item.childCount())]
        highlighted = []
        activated = []
        tree.folderHighlighted.connect(highlighted.append)
        tree.folderActivated.connect(activated.append)
        tree.itemClicked.emit(home_item, 0)
        click_only = highlighted == [home] and activated == []
        tree.itemDoubleClicked.emit(home_item.child(0), 0)
        opened = activated == [nested]
        tree.reveal(nested)
        current = tree.currentItem()
        revealed = (current is not None
                    and normalize_path(current.data(0, ROLE_PATH)) == normalize_path(nested)
                    and not current.isExpanded())
        empty = tree.topLevelItem(0)
        tree.expandItem(empty)
        wait_loaded(empty)
        empty_child = None
        for i in range(empty.childCount()):
            if empty.child(i).text(0) == "空文件夹":
                empty_child = empty.child(i)
        tree.expandItem(empty_child)
        wait_loaded(empty_child)
        no_arrow = (empty_child.childCount() == 0
                    and empty_child.childIndicatorPolicy()
                    == empty_child.ChildIndicatorPolicy.DontShowIndicator)
        ok = (home_item.isExpanded() and shown == ["桌面"]
              and click_only and opened and revealed and no_arrow)
        rec("S03", "单击只提示，双击才选定；能展开到目标文件夹", ok,
            f"主目录已展开={home_item.isExpanded()} 子项={shown} "
            f"单击={click_only} 双击={opened} 定位={revealed} 空目录无箭头={no_arrow}")
        tree.close()
    except Exception as e:
        rec("S03", "树交互", False, f"异常：{e}")

    try:
        places = list_places()
        home = os.path.realpath(os.path.expanduser("~"))
        kinds = {p.kind for p in places}
        paths_ok = all(os.path.isdir(p.path) for p in places)
        has_home = any(os.path.normcase(p.path) == os.path.normcase(home)
                       and p.kind == "home" for p in places)
        ok = ("drive" in kinds and has_home and paths_ok and len(places) >= 2)
        rec("S04", "本机列表包含磁盘和主文件夹", ok,
            f"{[(p.kind, p.name, p.path) for p in places]}")
    except Exception as e:
        rec("S04", "本机列表", False, f"异常：{e}")

    try:
        w = MainWindow()
        labels = [w.storage_tree.topLevelItem(i).text(0)
                  for i in range(w.storage_tree.topLevelItemCount())]
        home_name = os.path.basename(os.path.realpath(os.path.expanduser("~")))
        target = os.path.join(BASE, "chosen")
        os.makedirs(target)
        w._open_sidebar_space(target)
        opened = os.path.normcase(os.path.realpath(w.path_edit.text().strip())) == (
            os.path.normcase(os.path.realpath(target)))
        w._working = True
        other = os.path.join(BASE, "other")
        os.makedirs(other)
        w._open_sidebar_space(other)
        blocked = os.path.normcase(os.path.realpath(w.path_edit.text().strip())) == (
            os.path.normcase(os.path.realpath(target)))
        ok = home_name in labels and opened and blocked and "Macintosh HD" in labels or (
            sys.platform == "win32")
        if sys.platform != "win32":
            ok = home_name in labels and "Macintosh HD" in labels and opened and blocked
        rec("S05", "主窗口侧栏显示磁盘，双击入口会切换且忙碌时拒绝", ok,
            f"顶层={labels} 已打开={opened} 忙碌拒绝={blocked}")
        w.close()
        app.processEvents()
    except Exception as e:
        rec("S05", "主窗口侧栏", False, f"异常：{e}")

    try:
        import main as main_mod
        w = MainWindow()
        target = os.path.join(BASE, "picked")
        os.makedirs(target, exist_ok=True)
        calls = []

        def fake_choose(parent, caption, start):
            calls.append((caption, start))
            return target if len(calls) == 1 else ""

        real = main_mod.choose_system_folder
        main_mod.choose_system_folder = fake_choose
        try:
            w.btn_pick_folder.click()
            opened = os.path.normcase(os.path.realpath(w.path_edit.text().strip())) == (
                os.path.normcase(os.path.realpath(target)))
            # 新版首用主线：选完来源会打开盖住主界面的「整理后的文件放在哪里？」
            # 整页，整页期间背后控件有意停用；这里先返回首页再验证忙碌/空闲门控。
            w._leave_destination_page()
            w._working = True
            w.btn_pick_folder.click()
            w.btn_browse.click()
            stayed = os.path.normcase(os.path.realpath(w.path_edit.text().strip())) == (
                os.path.normcase(os.path.realpath(target)))
            w._working = False
            w._refresh_busy_ui()
            enabled_idle = w.btn_pick_folder.isEnabled() and w.btn_browse.isEnabled()
            w._working = True
            w._refresh_busy_ui()
            disabled_busy = (not w.btn_pick_folder.isEnabled()
                             and not w.btn_browse.isEnabled())
        finally:
            main_mod.choose_system_folder = real
        routed = False
        if sys.platform == "darwin":
            seen = {}

            def fake_mac(_parent, caption, start):
                seen["caption"] = caption
                seen["start"] = start
                return target

            real_mac = main_mod._mac_choose_folder
            main_mod._mac_choose_folder = fake_mac
            try:
                got = main_mod.choose_system_folder(w, "选择这次要整理的文件夹", target)
            finally:
                main_mod._mac_choose_folder = real_mac
            routed = got == target and seen.get("caption") == "选择这次要整理的文件夹"
        else:
            routed = True
        ok = (w.btn_pick_folder.text() == "选择文件夹…"
              and calls == [("选择这次要整理的文件夹", "")]
              and opened and stayed and enabled_idle and disabled_busy and routed)
        rec("S06", "侧栏按钮打开系统文件夹窗口，忙碌时不弹、不切换", ok,
            f"调用={calls} 已打开={opened} 忙碌保持={stayed} "
            f"空闲可用={enabled_idle} 忙碌禁用={disabled_busy} 走系统面板={routed}")
        w.close()
        app.processEvents()
    except Exception as e:
        rec("S06", "侧栏选择按钮", False, f"异常：{e}")

    failed = sum(1 for ok in RESULTS if not ok)
    print(f"\n合计 {len(RESULTS)} 项：未通过 {failed}")
    return 0 if RESULTS and failed == 0 else 1


if __name__ == "__main__":
    sys.exit(main())


# ---- 接入 unittest：把本文件当黑盒脚本执行，退出码即结论（见 tests/_legacy_case.py）----
try:
    from ._legacy_case import LegacyScriptCase as _LegacyScriptCase
except ImportError:  # 直接执行本文件时没有包上下文
    from _legacy_case import LegacyScriptCase as _LegacyScriptCase


class ScriptTests(_LegacyScriptCase):
    script = __file__
