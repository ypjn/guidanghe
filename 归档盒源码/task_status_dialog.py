"""任务状态详情。只读当前快照，不重新扫描。"""

from __future__ import annotations

import platform

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QGuiApplication
from PySide6.QtWidgets import (
    QDialog, QHBoxLayout, QLabel, QPushButton, QTextEdit, QVBoxLayout,
)

from task_status import diagnostic_summary, render_status, source_commit


class TaskStatusDialog(QDialog):
    def __init__(self, host):
        super().__init__(host)
        self.host = host
        self.setWindowTitle("任务状态")
        self.setModal(False)
        self.resize(520, 420)
        self.headline = QLabel("空闲")
        self.headline.setWordWrap(True)
        self.headline.setStyleSheet("font-size:16px;font-weight:650;")
        self.detail = QLabel("")
        self.detail.setWordWrap(True)
        self.body = QTextEdit()
        self.body.setReadOnly(True)
        copy_btn = QPushButton("复制诊断摘要")
        copy_btn.clicked.connect(self._copy)
        close_btn = QPushButton("关闭")
        close_btn.clicked.connect(self.hide)
        row = QHBoxLayout()
        row.addWidget(copy_btn)
        row.addStretch(1)
        row.addWidget(close_btn)
        lay = QVBoxLayout(self)
        lay.addWidget(self.headline)
        lay.addWidget(self.detail)
        lay.addWidget(self.body, 1)
        lay.addLayout(row)
        self._timer = QTimer(self)
        self._timer.setInterval(400)
        self._timer.timeout.connect(self.refresh)

    def refresh(self) -> None:
        import time
        ledger = self.host.task.ledger
        now = time.monotonic()
        view = ledger.view()
        head, detail = render_status(view, now)
        self.headline.setText(head)
        self.detail.setText(detail)
        self.body.setPlainText(diagnostic_summary(
            view,
            commit=source_commit(),
            system=platform.platform(),
            now=now,
        ))

    def _copy(self) -> None:
        self.refresh()
        QGuiApplication.clipboard().setText(self.body.toPlainText())
        self.detail.setText("已复制诊断摘要。里面没有路径、正文和密钥。")

    def showEvent(self, event):
        self.refresh()
        self._timer.start()
        super().showEvent(event)

    def hideEvent(self, event):
        self._timer.stop()
        super().hideEvent(event)
