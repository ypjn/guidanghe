"""助手请求线程的宿主。窗口关掉以后，线程仍由主窗口持有到结束。"""

from __future__ import annotations

from PySide6.QtCore import QObject


class AssistantJobHost(QObject):
    def __init__(self, parent=None):
        super().__init__(parent)
        self._workers: list = []

    def adopt(self, worker) -> None:
        worker.setParent(self)
        if worker not in self._workers:
            self._workers.append(worker)
        worker.finished.connect(lambda worker=worker: self._drop(worker))

    def _drop(self, worker) -> None:
        if worker in self._workers and not worker.isRunning():
            self._workers.remove(worker)
        worker.deleteLater()

    def running_workers(self) -> list:
        return [worker for worker in list(self._workers) if worker.isRunning()]
