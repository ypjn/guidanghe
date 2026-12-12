"""API 配置的离线说明。不联网，也不改已经填好的字段。"""

from __future__ import annotations

from PySide6.QtWidgets import QDialog, QMessageBox, QPushButton, QTextBrowser, QVBoxLayout

from ai_fallback import DEEPSEEK_BASE, DEEPSEEK_MODEL


_PAGE = f"""
<h3>配置 AI 接口</h3>
<p>归档盒默认不用模型。没有 Key、断网时，查找、任务状态和整理草案仍然可用。</p>
<p>云端和本机是两种连接，在「设置 → 配置 AI 接口…」里分开选。</p>
<ol>
<li>云端：到厂商自己的控制台创建 Key，粘贴到 API Key。归档盒不提供 Key，也不会把 Key 放进工作台记录。</li>
<li>使用 DeepSeek 时，选择 DeepSeek 并填写自己的 Key。官方地址为 <code>{DEEPSEEK_BASE}</code>，推荐模型为 <code>{DEEPSEEK_MODEL}</code>。</li>
<li>本机 Ollama 是选装。只有当前模型和这次试跑都成功，才能在本地模型窗口里启用。换模型或试跑失败后，不能沿用上一次的就绪。</li>
<li>工作台里点「确认发送」才会按当时列出的文件和字段外发。回车只是提交问题。</li>
<li>识别只会填写表单。保存后仍需通过实际请求确认连接可用。</li>
</ol>
"""


def show_offline_demo(parent):
    QMessageBox.information(
        parent, "AI 演示（离线）",
        "以下是预设示例，全程不联网，不读取或移动你的文件。\n\n"
        "高等数学-第一章笔记.txt → 高等数学\n文件名里有明确的课程名称。\n\n"
        "无标题.pdf → 待定\n缺少判断依据，先留在原处。\n\n"
        "真实使用时，先核对建议，再采纳到预览。确认整理后才会移动文件。")


class AiGuideDialog(QDialog):
    def __init__(self, parent=None, *, from_menu=False):
        super().__init__(parent)
        self.setWindowTitle("API 配置引导")
        self.setAccessibleName("API 配置引导")
        self.resize(520, 420)
        page = QTextBrowser()
        page.setHtml(_PAGE)
        page.setOpenLinks(False)
        close = QPushButton("打开配置" if from_menu else "返回配置")
        close.setAutoDefault(False)
        close.clicked.connect(self.accept)
        lay = QVBoxLayout(self)
        lay.addWidget(page, 1)
        lay.addWidget(close)
