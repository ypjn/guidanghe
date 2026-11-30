"""放置代理的目录监视。变化攒 10 秒，删除再等 60 秒，整目录 3600 秒核对一次。"""

from __future__ import annotations

import os
import time

COALESCE_SECONDS = 10
DELETE_DELAY_SECONDS = 60
RECONCILE_SECONDS = 3600


class LibraryWatch:
    def __init__(self, observer_factory=None, clock=None):
        self._factory = observer_factory
        self._clock = clock or time.monotonic
        self._pending: dict[str, tuple[str, float]] = {}
        self._last_reconcile: float | None = None
        self._observer = None
        self._root = ""

    def note(self, path: str, kind: str) -> None:
        if not path or kind not in {"changed", "deleted"}:
            return
        self._pending[path] = (kind, self._clock())

    def due(self, now: float | None = None) -> tuple[list[tuple[str, str]], bool]:
        current = self._clock() if now is None else now
        ready: list[tuple[str, str]] = []
        for path, (kind, stamp) in list(self._pending.items()):
            wait = COALESCE_SECONDS if kind == "changed" else DELETE_DELAY_SECONDS
            if current - stamp >= wait:
                ready.append((path, kind))
                del self._pending[path]
        if self._last_reconcile is None:
            reconcile = True
        else:
            reconcile = current - self._last_reconcile >= RECONCILE_SECONDS
        return ready, reconcile

    def mark_reconciled(self, now: float | None = None) -> None:
        self._last_reconcile = self._clock() if now is None else now

    def start(self, root: str) -> None:
        self.stop()
        if not root or not os.path.isdir(root):
            return
        self._root = os.path.abspath(root)
        if self._factory is None:
            from watchdog.events import FileSystemEventHandler
            from watchdog.observers import Observer

            observer = Observer()
            handler = _event_handler(self, FileSystemEventHandler)
        else:
            observer = self._factory()
            handler = _event_handler(self, object)
        observer.schedule(handler, self._root, recursive=True)
        starter = getattr(observer, "start", None)
        if callable(starter):
            starter()
        self._observer = observer

    def stop(self) -> None:
        observer = self._observer
        self._observer = None
        self._root = ""
        if observer is None:
            return
        stopper = getattr(observer, "stop", None)
        if callable(stopper):
            stopper()
        join = getattr(observer, "join", None)
        if callable(join):
            try:
                join(timeout=2)
            except TypeError:
                join()
            except Exception:
                pass


def _event_handler(watch: LibraryWatch, base: type):
    class _Handler(base):
        def on_created(self, event):
            watch.note(getattr(event, "src_path", ""), "changed")

        def on_modified(self, event):
            watch.note(getattr(event, "src_path", ""), "changed")

        def on_moved(self, event):
            dest = getattr(event, "dest_path", "") or getattr(event, "src_path", "")
            watch.note(dest, "changed")

        def on_deleted(self, event):
            watch.note(getattr(event, "src_path", ""), "deleted")

    return _Handler()
