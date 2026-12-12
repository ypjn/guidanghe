"""AI 接口配置：粘贴密钥或脚本，自动识别常见 OpenAI 兼容厂商。"""

from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QCheckBox,
    QDialog,
    QDialogButtonBox,
    QFormLayout,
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
    apply_provider_defaults,
    compatible_model,
    detect_from_paste,
    get_provider,
    is_local_ollama,
    loopback_host,
    normalize_base_url,
    provider_choices,
    save_settings,
)


class AiSettingsDialog(QDialog):
    def __init__(self, settings: AiSettings, parent=None):
        super().__init__(parent)
        self.setWindowTitle("配置 AI 接口")
        self.setMinimumWidth(560)
        self._settings = AiSettings(
            base_url=settings.base_url,
            model=settings.model,
            api_key=settings.api_key,
            enabled=settings.enabled,
            provider_id=settings.provider_id,
            setup_dismissed=settings.setup_dismissed,
        )
        self._build_ui()
        self._load_into_form()

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(16, 14, 16, 14)
        root.setSpacing(10)

        intro = QLabel(
            "离线整理无需 API Key。要使用云端 AI，可在下方选择厂商并填写密钥，"
            "或把厂商提供的接口示例粘贴到这里。识别和保存都不会发送测试请求。"
        )
        intro.setWordWrap(True)
        intro.setStyleSheet("color:#334155;")
        root.addWidget(intro)

        paste_row = QHBoxLayout()
        self.paste_edit = QPlainTextEdit()
        self.paste_edit.setUndoRedoEnabled(False)
        self.paste_edit.setPlaceholderText(
            "粘贴 API Key，或整段 curl / 环境变量脚本……\n"
            "例如：sk-...  或  https://api.deepseek.com/v1 + Authorization: Bearer sk-...")
        self.paste_edit.setFixedHeight(88)
        paste_row.addWidget(self.paste_edit, stretch=1)
        self.btn_detect = QPushButton("识别并填入")
        self.btn_detect.setProperty("role", "primary")
        self.btn_detect.clicked.connect(self._on_detect)
        paste_row.addWidget(self.btn_detect, alignment=Qt.AlignmentFlag.AlignTop)
        self.btn_local = QPushButton("本地模型…")
        self.btn_local.clicked.connect(self._open_local_model)
        paste_row.addWidget(self.btn_local, alignment=Qt.AlignmentFlag.AlignTop)
        self.btn_task = QPushButton("查看任务状态")
        self.btn_task.clicked.connect(self._open_task_status)
        paste_row.addWidget(self.btn_task, alignment=Qt.AlignmentFlag.AlignTop)
        root.addLayout(paste_row)

        self.detect_label = QLabel("")
        self.detect_label.setTextFormat(Qt.TextFormat.PlainText)
        self.detect_label.setWordWrap(True)
        self.detect_label.setStyleSheet("color:#1D4ED8;font-size:12px;")
        root.addWidget(self.detect_label)

        form = QFormLayout()
        form.setHorizontalSpacing(12)
        form.setVerticalSpacing(8)

        self.provider_combo = QComboBox()
        for provider_id, name in provider_choices():
            self.provider_combo.addItem(name, provider_id)
        self.provider_combo.currentIndexChanged.connect(self._on_provider_changed)
        form.addRow("厂商", self.provider_combo)

        self.base_url_edit = QLineEdit()
        self.base_url_edit.setPlaceholderText("https://api.example.com/v1")
        form.addRow("接口地址", self.base_url_edit)

        self.model_edit = QLineEdit()
        self.model_edit.setPlaceholderText("模型名")
        form.addRow("模型", self.model_edit)

        self.key_edit = QLineEdit()
        self.key_edit.setEchoMode(QLineEdit.EchoMode.Password)
        self.key_edit.setPlaceholderText("你自己的 API Key")
        key_row = QWidget()
        key_lay = QHBoxLayout(key_row)
        key_lay.setContentsMargins(0, 0, 0, 0)
        key_lay.addWidget(self.key_edit, 1)
        self.btn_key_help = QPushButton("填写帮助")
        self.btn_key_help.setAutoDefault(False)
        self.btn_key_help.clicked.connect(self._open_guide)
        key_lay.addWidget(self.btn_key_help)
        form.addRow("API Key", key_row)

        self.enabled_check = QCheckBox("启用「待定或识别失败时问 AI」")
        form.addRow("", self.enabled_check)
        root.addLayout(form)

        tip = QLabel(
            "启用上面的选项后，生成预览时可能向所选服务商发送待定文件的信息。"
            "密钥保存在本机应用数据目录。请先核对接口地址和模型。"
        )
        tip.setWordWrap(True)
        tip.setStyleSheet("color:#64748B;font-size:12px;")
        root.addWidget(tip)

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Save
            | QDialogButtonBox.StandardButton.Cancel)
        buttons.button(QDialogButtonBox.StandardButton.Save).setText("保存")
        buttons.button(QDialogButtonBox.StandardButton.Cancel).setText("取消")
        buttons.accepted.connect(self._on_save)
        buttons.rejected.connect(self.reject)
        root.addWidget(buttons)
        self.feedback = install(root, self.detect_label, hide_source=False)

    def _load_into_form(self) -> None:
        idx = self.provider_combo.findData(self._settings.provider_id)
        if idx < 0:
            idx = self.provider_combo.findData("custom")
        self.provider_combo.blockSignals(True)
        self.provider_combo.setCurrentIndex(max(0, idx))
        self.provider_combo.blockSignals(False)
        self.base_url_edit.setText(self._settings.base_url)
        self.model_edit.setText(self._settings.model)
        self.key_edit.setText(self._settings.api_key)
        self.enabled_check.setChecked(bool(self._settings.enabled))

    def _on_provider_changed(self, *_args) -> None:
        provider_id = str(self.provider_combo.currentData() or "custom")
        self.detect_label.setText("")
        self.key_edit.clear()
        if provider_id == "custom":
            return
        spec = get_provider(provider_id)
        self.base_url_edit.setText(spec.base_url)
        self.model_edit.setText(spec.model)

    def _on_detect(self) -> None:
        text = self.paste_edit.toPlainText().strip()
        if not text:
            self.detect_label.setText(
                "上方粘贴区为空。可以粘贴接口示例，或直接在下方填写并保存。尚未验证连接。")
            return
        detected = detect_from_paste(text)
        if detected.confidence == "default" and not detected.api_key:
            self.detect_label.setText("没有识别到密钥或地址，请检查粘贴内容。尚未验证连接。")
            return
        if detected.confidence == "default":
            # 只有通用密钥时，尊重用户选定的厂商和自定义地址。
            self.key_edit.setText(detected.api_key)
            self.paste_edit.clear()
            self.detect_label.setText("已填入密钥，无法仅凭密钥确定厂商。请核对地址和模型。尚未验证连接。")
            return
        if normalize_base_url(self.base_url_edit.text()) != detected.base_url:
            self.key_edit.clear()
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
        self.paste_edit.clear()
        self.detect_label.setText(
            f"已识别接口设置：{detected.provider_name}。尚未验证连接。"
            + ("请填写 API Key。" if not self.key_edit.text() and detected.provider_id != "ollama" else ""))

    def _on_save(self) -> None:
        provider_id = str(self.provider_combo.currentData() or "custom")
        base_url = normalize_base_url(self.base_url_edit.text())
        model = self.model_edit.text().strip()
        api_key = self.key_edit.text().strip()
        enabled = bool(self.enabled_check.isChecked())
        local = provider_id == "ollama" and loopback_host(base_url) and bool(model)
        if enabled and not api_key and not local:
            self.feedback.reflect("要启用联网 AI，请先填写 API Key。本机回环上的 Ollama 不需要密钥。")
            QMessageBox.warning(self, "配置 AI 接口", "要启用联网 AI，请先填写 API Key。")
            return
        if enabled and not base_url:
            self.feedback.reflect("要启用联网 AI，请先填写接口地址。")
            QMessageBox.warning(self, "配置 AI 接口", "要启用联网 AI，请先填写接口地址。")
            return
        if provider_id != "custom" and (not base_url or not model):
            apply_provider_defaults(self._settings, provider_id)
            base_url = base_url or self._settings.base_url
            model = model or self._settings.model
            local = provider_id == "ollama" and loopback_host(base_url) and bool(model)
        self._settings.provider_id = provider_id
        self._settings.base_url = base_url
        self._settings.model = compatible_model(provider_id, base_url, model)
        self._settings.api_key = api_key
        self._settings.enabled = bool(enabled and base_url and (api_key or local or is_local_ollama(self._settings)))
        self._settings.setup_dismissed = True
        try:
            save_settings(self._settings)
        except OSError as exc:
            self.feedback.reflect(f"设置没能保存到磁盘：{exc}")
            QMessageBox.warning(
                self, "配置 AI 接口",
                f"设置没能保存到磁盘：\n{exc}")
            return
        self.accept()

    def _open_guide(self) -> None:
        from ai_guide import AiGuideDialog
        AiGuideDialog(self).exec()

    def _open_local_model(self) -> None:
        from local_model_dialog import LocalModelDialog
        host = self.parent() or self
        dlg = LocalModelDialog(self._settings, host)
        dlg.show()
        dlg.raise_()
        dlg.activateWindow()

    def _open_task_status(self) -> None:
        host = self.parent()
        if host is not None and hasattr(host, "on_show_task_status"):
            host.on_show_task_status()

    def result_settings(self) -> AiSettings:
        return self._settings
