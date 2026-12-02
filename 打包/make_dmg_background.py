"""安装窗口背景，按 GitHub 上 create-dmg 的常用尺寸。

窗口 660×400 点。图标中心在 (165, 200) 和 (495, 200)，图标边长 100。
图按 2 倍像素画，并标成 144 DPI，Finder 仍把它当成 660×400 点。
"""

from __future__ import annotations

import os
import sys

from PySide6.QtCore import QPointF, Qt
from PySide6.QtGui import QColor, QFont, QImage, QPainter, QPen


WIDTH = 660
HEIGHT = 400
SCALE = 2


def _chevron(painter: QPainter, x: float, y: float, size: float, color: QColor) -> None:
    painter.setPen(QPen(color, 2.4, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
    painter.setBrush(Qt.BrushStyle.NoBrush)
    painter.drawPolyline(
        [
            QPointF(x, y - size * 0.42),
            QPointF(x + size * 0.34, y),
            QPointF(x, y + size * 0.42),
        ]
    )


def draw() -> QImage:
    image = QImage(WIDTH * SCALE, HEIGHT * SCALE, QImage.Format.Format_ARGB32)
    dots = int(round(144 / 0.0254))
    image.setDotsPerMeterX(dots)
    image.setDotsPerMeterY(dots)
    painter = QPainter(image)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    painter.setRenderHint(QPainter.RenderHint.TextAntialiasing)
    painter.scale(SCALE, SCALE)

    painter.fillRect(0, 0, WIDTH, HEIGHT, QColor("#F4F4F5"))
    painter.fillRect(0, 0, WIDTH, 92, QColor("#FFFFFF"))
    painter.setPen(QPen(QColor("#E4E4E7"), 1))
    painter.drawLine(0, 92, WIDTH, 92)

    font = QFont("PingFang SC")
    font.setPixelSize(18)
    font.setWeight(QFont.Weight.Medium)
    painter.setFont(font)
    painter.setPen(QColor("#27272A"))
    painter.drawText(
        0, 28, WIDTH, 28,
        int(Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignVCenter),
        "把归档盒拖到右边的应用程序文件夹",
    )

    # 箭头对准两个图标的中心，y = 200。
    colors = (QColor(113, 113, 122, 140), QColor(82, 82, 91, 200), QColor(39, 39, 42, 255))
    start = 292
    for index, color in enumerate(colors):
        _chevron(painter, start + index * 22, 200, 28, color)

    painter.end()
    return image


def main() -> int:
    from PySide6.QtWidgets import QApplication

    QApplication.instance() or QApplication([])
    root = os.path.dirname(os.path.abspath(__file__))
    path = os.path.join(root, "assets", "dmg-background.png")
    os.makedirs(os.path.dirname(path), exist_ok=True)
    if not draw().save(path, "PNG"):
        print("无法写入安装背景", file=sys.stderr)
        return 1
    print(path)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
