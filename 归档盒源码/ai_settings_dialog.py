"""联网 AI：先选厂商，再贴这一家的密钥。选中哪一家，密钥就归哪一家。"""

from __future__ import annotations

from PySide6.QtCore import Qt, QThread, QUrl, Signal
from PySide6.QtGui import QDesktopServices, QFont, QGuiApplication, QPainter, QPen, QColor
from PySide6.QtWidgets import (
    QCheckBox,
    QDialog,
    QDialogButtonBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QPlainTextEdit,
    QVBoxLayout,
    QWidget,
)

from operation_feedback import install
from fit_combo import FitComboBox as QComboBox
from ai_fallback import (
    AiSettings,
    AiStop,
    apply_provider_defaults,
    detect_from_paste,
    get_provider,
    normalize_base_url,
    probe_settings,
    provider_choices,
    save_settings,
)

OLLAMA_AGENT_PROMPT = (
    "请在这台 Mac 上安装并启动 Ollama，拉下一个能用的模型，"
    "确认 http://127.0.0.1:11434/v1 可以访问。"
    "配好后我回到归档盒，选择「Ollama 本地」，点测试连接。"
)

_TUTORIALS = {
    "deepseek": (
        "打开 DeepSeek 的密钥页面并登录。",
        "新建一个 API Key。",
        "复制密钥，贴回下面的输入框。",
    ),
    "openai": (
        "打开 OpenAI 的密钥页面并登录。",
        "新建一个 API Key。",
        "复制密钥，贴回下面的输入框。",
    ),
    "moonshot": (
        "打开月之暗面的密钥页面并登录。",
        "新建一个 API Key。",
        "复制密钥，贴回下面的输入框。",
    ),
    "dashscope": (
        "打开通义千问的密钥页面并登录。",
        "新建一个 API Key。",
        "复制密钥，贴回下面的输入框。",
    ),
    "zhipu": (
        "打开智谱的密钥页面并登录。",
        "新建一个 API Key。",
        "复制密钥，贴回下面的输入框。",
    ),
    "siliconflow": (
        "打开硅基流动的密钥页面并登录。",
        "新建一个 API Key。",
        "复制密钥，贴回下面的输入框。",
    ),
    "openrouter": (
        "打开 OpenRouter 的密钥页面并登录。",
        "新建一个 API Key。",
        "复制密钥，贴回下面的输入框。",
    ),
    "groq": (
        "打开 Groq 的密钥页面并登录。",
        "新建一个 API Key。",
        "复制密钥，贴回下面的输入框。",
    ),
    "ollama": (
        "在这台电脑上安装 Ollama。不熟悉的话，把要求交给助手。",
        "启动 Ollama，并拉下一个模型。",
        "回到这里点测试连接。通了再保存。",
    ),
    "custom": (
        "向这家服务商要 OpenAI 兼容的接口地址。",
        "确认模型名和 API Key。",
        "把地址、模型名和密钥填在下面。",
    ),
}


class _PictureStep(QWidget):
    """一张图加一句说明。图是步骤示意，不是厂商控制台的截图。"""

    def __init__(self, number: int, caption: str, parent=None):
        super().__init__(parent)
        self._number = number
        self._caption = caption
        self.setFixedSize(168, 132)

    def set_caption(self, caption: str) -> None:
        self._caption = caption
        self.update()

    def paintEvent(self, event) -> None:  # noqa: N802
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(QPen(QColor("#CBD5E1")))
        painter.setBrush(QColor("#F8FAFC"))
        painter.drawRoundedRect(self.rect().adjusted(1, 1, -2, -2), 8, 8)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor("#245B8C"))
        painter.drawEllipse(16, 16, 28, 28)
        painter.setPen(QColor("#FFFFFF"))
        font = QFont(self.font())
        font.setBold(True)
        painter.setFont(font)
        painter.drawText(16, 16, 28, 28, Qt.AlignmentFlag.AlignCenter, str(self._number))
        painter.setPen(QColor("#334155"))
        body = QFont(self.font())
        body.setPixelSize(12)
        painter.setFont(body)
        painter.drawText(
            self.rect().adjusted(14, 54, -14, -10),
            int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop
                | Qt.TextFlag.TextWordWrap),
            self._caption,
        )
        painter.end()


class _ProbeThread(QThread):
    finished_with = Signal(bool, str)

    def __init__(self, settings: AiSettings, parent=None):
        super().__init__(parent)
        self._settings = settings

    def run(self) -> None:
        try:
            probe_settings(self._settings, timeout=20)
        except AiStop as exc:
            self.finished_with.emit(False, str(exc))
            return
        except Exception as exc:  # noqa: BLE001 — 测试失败要显示在窗口上
            self.finished_with.emit(False, f"测试没有完成：{exc}")
            return
        self.finished_with.emit(True, "")


class AiSettingsDialog(QDialog):
    def __init__(self, settings: AiSettings, parent=None):
        super().__init__(parent)
        self.setWindowTitle("联网 AI")
        self.setMinimumWidth(640)
        self._settings = AiSettings(
            base_url=settings.base_url,
            model=settings.model,
            api_key=settings.api_key,
            enabled=settings.enabled,
            provider_id=settings.provider_id,
            setup_dismissed=settings.setup_dismissed,
        )
        self._probe: _ProbeThread | None = None
        self._probe_stamp: tuple | None = None
        self._build_ui()
        self._load_into_form()

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(16, 14, 16, 14)
        root.setSpacing(10)

        intro = QLabel(
            "选择要用的厂商。密钥只发给这一家，归档盒不提供密钥。"
            "拿不准的文件要等你勾选下面的开关才会发请求。"
        )
        intro.setWordWrap(True)
        intro.setStyleSheet("color:#334155;")
        root.addWidget(intro)

        provider_row = QHBoxLayout()
        provider_row.addWidget(QLabel("用哪一家"))
        self.provider_combo = QComboBox()
        for provider_id, name in provider_choices():
            label = "DeepSeek（推荐）" if provider_id == "deepseek" else name
            self.provider_combo.addItem(label, provider_id)
        self.provider_combo.currentIndexChanged.connect(self._on_provider_changed)
        provider_row.addWidget(self.provider_combo, stretch=1)
        root.addLayout(provider_row)

        link_row = QHBoxLayout()
        self.link_btn = QPushButton("打开密钥页面")
        self.link_btn.clicked.connect(self._open_key_page)
        self.tutorial_btn = QPushButton("查看图文教程")
        self.tutorial_btn.setCheckable(True)
        self.tutorial_btn.toggled.connect(self._toggle_tutorial)
        link_row.addWidget(self.link_btn)
        link_row.addWidget(self.tutorial_btn)
        link_row.addStretch(1)
        root.addLayout(link_row)

        self.tutorial = QWidget()
        tutorial_layout = QHBoxLayout(self.tutorial)
        tutorial_layout.setContentsMargins(0, 0, 0, 0)
        self._pictures = [
            _PictureStep(1, ""),
            _PictureStep(2, ""),
            _PictureStep(3, ""),
        ]
        for picture in self._pictures:
            tutorial_layout.addWidget(picture)
        self.tutorial.hide()
        root.addWidget(self.tutorial)

        self.ollama_box = QLabel()
        self.ollama_box.setWordWrap(True)
        self.ollama_box.setStyleSheet("color:#334155;")
        self.ollama_box.setText(
            "这一家跑在你自己的电脑上，不需要 API Key。"
            "要用它，电脑上得先装好 Ollama，并已经在运行。"
            "不熟悉安装、命令行或本机服务的话，不必在这里硬配。"
            "交给 WorkBuddy 这类能操作这台电脑的助手来配，配好再回到这里测试，是更合适的做法。"
        )
        self.ollama_box.hide()
        root.addWidget(self.ollama_box)

        ollama_buttons = QHBoxLayout()
        self.btn_copy_agent = QPushButton("请助手配置")
        self.btn_copy_agent.clicked.connect(self._copy_agent_prompt)
        self.btn_show_local = QPushButton("我有基础，自己检查")
        self.btn_show_local.setCheckable(True)
        self.btn_show_local.toggled.connect(self._toggle_local_details)
        ollama_buttons.addWidget(self.btn_copy_agent)
        ollama_buttons.addWidget(self.btn_show_local)
        ollama_buttons.addStretch(1)
        self.ollama_buttons = QWidget()
        self.ollama_buttons.setLayout(ollama_buttons)
        self.ollama_buttons.hide()
        root.addWidget(self.ollama_buttons)

        self.local_details = QLabel()
        self.local_details.setWordWrap(True)
        self.local_details.setStyleSheet("color:#475569;")
        self.local_details.hide()
        root.addWidget(self.local_details)

        self.key_edit = QLineEdit()
        self.key_edit.setEchoMode(QLineEdit.EchoMode.Password)
        self.key_edit.setPlaceholderText("把这一家的 API Key 贴在这里")
        self.key_edit.textChanged.connect(self._invalidate_probe)
        key_row = QHBoxLayout()
        self.key_label = QLabel("API Key")
        key_row.addWidget(self.key_label)
        key_row.addWidget(self.key_edit, stretch=1)
        root.addLayout(key_row)

        self.base_url_edit = QLineEdit()
        self.base_url_edit.setPlaceholderText("https://api.example.com/v1")
        self.base_url_edit.textChanged.connect(self._invalidate_probe)
        self.model_edit = QLineEdit()
        self.model_edit.setPlaceholderText("模型名")
        self.model_edit.textChanged.connect(self._invalidate_probe)
        custom_row = QHBoxLayout()
        self.url_label = QLabel("接口地址")
        self.model_label = QLabel("模型")
        custom_row.addWidget(self.url_label)
        custom_row.addWidget(self.base_url_edit, stretch=2)
        custom_row.addWidget(self.model_label)
        custom_row.addWidget(self.model_edit, stretch=1)
        root.addLayout(custom_row)

        test_row = QHBoxLayout()
        self.btn_test = QPushButton("测试连接")
        self.btn_test.setDefault(True)
        self.btn_test.clicked.connect(self._on_test)
        self.status = QLabel("")
        self.status.setWordWrap(True)
        test_row.addWidget(self.btn_test)
        test_row.addWidget(self.status, stretch=1)
        root.addLayout(test_row)

        self.advanced_toggle = QPushButton("高级：粘贴厂商脚本")
        self.advanced_toggle.setCheckable(True)
        self.advanced_toggle.toggled.connect(self._toggle_advanced)
        root.addWidget(self.advanced_toggle, alignment=Qt.AlignmentFlag.AlignLeft)

        self.advanced = QWidget()
        advanced_layout = QVBoxLayout(self.advanced)
        advanced_layout.setContentsMargins(0, 0, 0, 0)
        self.paste_edit = QPlainTextEdit()
        self.paste_edit.setPlaceholderText(
            "粘贴整段 curl 或环境变量脚本。识别结果会改到上面选中的厂商。"
        )
        self.paste_edit.setFixedHeight(72)
        advanced_layout.addWidget(self.paste_edit)
        self.btn_detect = QPushButton("识别并填入")
        self.btn_detect.clicked.connect(self._on_detect)
        advanced_layout.addWidget(self.btn_detect, alignment=Qt.AlignmentFlag.AlignLeft)
        self.advanced.hide()
        root.addWidget(self.advanced)

        self.enabled_check = QCheckBox("拿不准的文件问联网 AI")
        root.addWidget(self.enabled_check)

        tip = QLabel(
            "整理、预览和撤销不需要这把密钥。密钥保存在本机应用数据目录，不会上传到归档盒的服务器。"
        )
        tip.setWordWrap(True)
        tip.setStyleSheet("color:#64748B;font-size:12px;")
        root.addWidget(tip)

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Save
            | QDialogButtonBox.StandardButton.Cancel)
        self._btn_save = buttons.button(QDialogButtonBox.StandardButton.Save)
        self._btn_save.setText("保存")
        self._btn_save.setAutoDefault(False)
        self._btn_save.setVisible(False)
        buttons.button(QDialogButtonBox.StandardButton.Cancel).setText("取消")
        buttons.accepted.connect(self._on_save)
        buttons.rejected.connect(self.reject)
        root.addWidget(buttons)
        self.feedback = install(root, self.status, hide_source=False)

    def _load_into_form(self) -> None:
        idx = self.provider_combo.findData(self._settings.provider_id or "deepseek")
        if idx < 0:
            idx = self.provider_combo.findData("deepseek")
        self.provider_combo.blockSignals(True)
        self.provider_combo.setCurrentIndex(max(0, idx))
        self.provider_combo.blockSignals(False)
        self.base_url_edit.setText(self._settings.base_url)
        self.model_edit.setText(self._settings.model)
        self.key_edit.setText(self._settings.api_key)
        self.enabled_check.setChecked(bool(self._settings.enabled))
        self._sync_provider_ui(keep_custom_fields=True)
        self._invalidate_probe()

    def _selected_id(self) -> str:
        return str(self.provider_combo.currentData() or "deepseek")

    def _draft(self) -> AiSettings:
        provider_id = self._selected_id()
        spec = get_provider(provider_id)
        if provider_id == "custom":
            base_url = normalize_base_url(self.base_url_edit.text())
            model = self.model_edit.text().strip()
        else:
            base_url = spec.base_url
            model = spec.model
        api_key = "" if provider_id == "ollama" else self.key_edit.text().strip()
        return AiSettings(
            base_url=base_url,
            model=model,
            api_key=api_key,
            enabled=False,
            provider_id=provider_id,
        )

    def _stamp(self) -> tuple:
        draft = self._draft()
        return (draft.provider_id, draft.base_url, draft.model, draft.api_key)

    def _sync_provider_ui(self, keep_custom_fields: bool = False) -> None:
        provider_id = self._selected_id()
        spec = get_provider(provider_id)
        ollama = provider_id == "ollama"
        custom = provider_id == "custom"
        self.link_btn.setVisible(bool(spec.key_page_url))
        if spec.key_page_url:
            self.link_btn.setText(f"打开{spec.name}密钥页面")
        self.ollama_box.setVisible(ollama)
        self.ollama_buttons.setVisible(ollama)
        self.local_details.setVisible(ollama and self.btn_show_local.isChecked())
        if ollama:
            self.local_details.setText(
                f"地址 {spec.base_url}\n模型 {spec.model}\n"
                "确认本机已经启动后，点测试连接。"
            )
        self.key_label.setVisible(not ollama)
        self.key_edit.setVisible(not ollama)
        for widget in (self.url_label, self.base_url_edit, self.model_label, self.model_edit):
            widget.setVisible(custom)
        if custom and not keep_custom_fields:
            if not self.base_url_edit.text().strip():
                self.base_url_edit.setText(self._settings.base_url)
            if not self.model_edit.text().strip():
                self.model_edit.setText(self._settings.model)
        captions = _TUTORIALS.get(provider_id, _TUTORIALS["custom"])
        for picture, caption in zip(self._pictures, captions):
            picture.set_caption(caption)
        can_test = self._draft().ready()
        self.btn_test.setEnabled(can_test and not (self._probe and self._probe.isRunning()))

    def _on_provider_changed(self, *_args) -> None:
        provider_id = self._selected_id()
        if provider_id not in ("custom",):
            spec = get_provider(provider_id)
            self.base_url_edit.setText(spec.base_url)
            self.model_edit.setText(spec.model)
        self._sync_provider_ui()
        self._invalidate_probe()

    def _invalidate_probe(self, *_args) -> None:
        if self._probe_stamp != self._stamp():
            self._probe_stamp = None
            self._btn_save.setVisible(False)
            if self.status.text() in ("密钥可用", "本机 Ollama 可以访问。"):
                self.status.setText("")
        self.btn_test.setEnabled(
            self._draft().ready() and not (self._probe and self._probe.isRunning()))

    def _toggle_tutorial(self, checked: bool) -> None:
        self.tutorial.setVisible(checked)

    def _toggle_advanced(self, checked: bool) -> None:
        self.advanced.setVisible(checked)

    def _toggle_local_details(self, checked: bool) -> None:
        self.local_details.setVisible(checked and self._selected_id() == "ollama")

    def _open_key_page(self) -> None:
        url = get_provider(self._selected_id()).key_page_url
        if url:
            QDesktopServices.openUrl(QUrl(url))

    def _copy_agent_prompt(self) -> None:
        QGuiApplication.clipboard().setText(OLLAMA_AGENT_PROMPT)
        self.status.setText("已复制。贴给 WorkBuddy 或同类助手。")
        self.feedback.reflect(self.status.text())

    def _on_detect(self) -> None:
        text = self.paste_edit.toPlainText().strip()
        if not text:
            text = self.key_edit.text().strip() or self.base_url_edit.text().strip()
        detected = detect_from_paste(text)
        idx = self.provider_combo.findData(detected.provider_id)
        if idx < 0:
            idx = self.provider_combo.findData("custom")
        self.provider_combo.blockSignals(True)
        self.provider_combo.setCurrentIndex(max(0, idx))
        self.provider_combo.blockSignals(False)
        self.base_url_edit.setText(detected.base_url)
        self.model_edit.setText(detected.model)
        if detected.api_key:
            self.key_edit.setText(detected.api_key)
        note = f"识别结果：{detected.provider_name}。"
        if detected.notes:
            note += " " + " ".join(detected.notes)
        self.status.setText(note)
        self.feedback.reflect(note)
        self._sync_provider_ui(keep_custom_fields=True)
        self._invalidate_probe()

    def _on_test(self) -> None:
        draft = self._draft()
        if not draft.ready():
            self.status.setText("先选择厂商并填入这一家的密钥。")
            self.feedback.reflect(self.status.text())
            return
        if self._probe is not None and self._probe.isRunning():
            return
        self.btn_test.setEnabled(False)
        self.status.setText("正在测试…")
        self._probe = _ProbeThread(draft, self)
        self._probe.finished_with.connect(self._on_probe_done)
        self._probe.start()

    def _on_probe_done(self, ok: bool, detail: str) -> None:
        self.btn_test.setEnabled(self._draft().ready())
        if not ok:
            if self._selected_id() == "ollama" and detail.startswith("连不上"):
                detail = (
                    "本机的 Ollama 还没就绪。有基础就检查它是否已启动；"
                    "否则把配置要求交给 WorkBuddy 这类助手。"
                )
            self.status.setText(detail)
            self.feedback.reflect(detail)
            self._btn_save.setVisible(False)
            self._probe_stamp = None
            return
        self._probe_stamp = self._stamp()
        text = "本机 Ollama 可以访问。" if self._selected_id() == "ollama" else "密钥可用"
        self.status.setText(text)
        self.feedback.reflect(text)
        self._btn_save.setVisible(True)

    def _on_save(self) -> None:
        draft = self._draft()
        if self._probe_stamp != self._stamp():
            self.feedback.reflect("先点测试连接。通了才能保存。")
            QMessageBox.warning(self, "联网 AI", "先点测试连接。通了才能保存。")
            return
        enabled = bool(self.enabled_check.isChecked())
        if enabled and draft.provider_id != "ollama" and not draft.api_key:
            self.feedback.reflect("要让拿不准的文件问联网 AI，请先填写 API Key。")
            QMessageBox.warning(self, "联网 AI", "要让拿不准的文件问联网 AI，请先填写 API Key。")
            return
        if enabled and not draft.base_url:
            self.feedback.reflect("要让拿不准的文件问联网 AI，请先填写接口地址。")
            QMessageBox.warning(self, "联网 AI", "要让拿不准的文件问联网 AI，请先填写接口地址。")
            return
        if draft.provider_id != "custom" and (not draft.base_url or not draft.model):
            apply_provider_defaults(draft, draft.provider_id)
        self._settings.provider_id = draft.provider_id
        self._settings.base_url = draft.base_url
        self._settings.model = draft.model
        self._settings.api_key = draft.api_key
        self._settings.enabled = bool(enabled and draft.ready())
        self._settings.setup_dismissed = True
        try:
            save_settings(self._settings)
        except OSError as exc:
            self.feedback.reflect(f"设置没能保存到磁盘：{exc}")
            QMessageBox.warning(self, "联网 AI", f"设置没能保存到磁盘：\n{exc}")
            return
        self.accept()

    def result_settings(self) -> AiSettings:
        return self._settings

    def reject(self) -> None:
        if self._probe is not None and self._probe.isRunning():
            self._probe.requestInterruption()
        super().reject()
