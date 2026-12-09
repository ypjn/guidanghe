"""API 配置的离线说明。不联网，也不改已经填好的字段。"""

from __future__ import annotations

from PySide6.QtWidgets import QDialog, QPushButton, QTextBrowser, QVBoxLayout


_PAGE = """
<h3>配置 AI 接口</h3>
<p>归档盒默认不用模型。没有 Key、断网时，查找、任务状态和整理草案仍然可用。</p>
<p>云端和本机是两种连接，在「设置 → 配置 AI 接口…」里分开选。</p>
<ol>
<li>云端：到厂商自己的控制台创建 Key，粘贴到 API Key。归档盒不提供 Key，也不会把 Key 放进工作台记录。</li>
<li>DeepSeek 可粘贴 Key 或文档里的 curl。地址一般是 <code>https://api.deepseek.com/v1</code>，模型是 <code>deepseek-flash</code>。</li>
<li>本机 Ollama 是选装。只有当前模型和这次试跑都成功，才能在本地模型窗口里启用。换模型或试跑失败后，不能沿用上一次的就绪。</li>
<li>工作台里点「确认发送」才会按当时列出的文件和字段外发。回车只是提交问题。</li>
<li>关闭这份说明会回到配置窗口，已经填写的地址、模型和 Key 还在。</li>
</ol>
"""


class AiGuideDialog(QDialog):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("API 配置引导")
        self.setAccessibleName("API 配置引导")
        self.resize(520, 420)
        page = QTextBrowser()
        page.setHtml(_PAGE)
        page.setOpenLinks(False)
        close = QPushButton("返回配置")
        close.setAutoDefault(False)
        close.clicked.connect(self.accept)
        lay = QVBoxLayout(self)
        lay.addWidget(page, 1)
        lay.addWidget(close)
