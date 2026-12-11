"""联网 AI：先选厂商，再贴这一家的密钥。选中哪一家，密钥就归哪一家。"""

from __future__ import annotations

from PySide6.QtCore import Qt, QThread, QUrl, Signal
from PySide6.QtGui import QDesktopServices, QFont, QGuiApplication, QPainter, QPen, QColor
from PySide6.QtWidgets import (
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
    list_ollama_models,
    normalize_base_url,
    ollama_agent_prompt,
    probe_settings,
    provider_choices,
    save_settings,
)

OLLAMA_AGENT_PROMPT = ollama_agent_prompt(get_provider("ollama").model)

_TUTORIAL_NOTES = {
    "deepseek": (
        "1. 用浏览器打开 https://platform.deepseek.com 并登录。"
        "2. 登录后在左侧找到 API keys，点 Create new API key。"
        "3. 复制生成的那一串字符。"
        "4. 回到归档盒，贴进下面的 API Key 框。"
        "5. 点测试连接。出现「密钥可用」后再保存。"
        "官网打不开：点「复制官网地址」，贴到浏览器再试；也可以点「先去整理」。"
        "余额不足时打开 https://platform.deepseek.com/top_up 。"
        "测试失败后，已经填写的内容会留着，可以改完再测。"
    ),
}

_TUTORIALS = {
    "deepseek": (
        "登录 platform.deepseek.com，打开左侧 API keys。",
        "点 Create new API key，复制新密钥。",
        "贴进本窗口下方的 API Key 框，再点测试连接。",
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
    finished_with = Signal(int, object, bool, str)

    def __init__(self, settings: AiSettings, token: int, stamp: tuple, parent=None):
        super().__init__(parent)
        self._settings = settings
        self._token = token
        self._stamp = stamp

    def run(self) -> None:
        try:
            text = probe_settings(self._settings, timeout=20)
        except AiStop as exc:
            self.finished_with.emit(self._token, self._stamp, False, str(exc))
            return
        except Exception as exc:  # noqa: BLE001 — 测试失败要显示在窗口上
            self.finished_with.emit(
                self._token, self._stamp, False, f"测试没有完成：{exc}")
            return
        self.finished_with.emit(self._token, self._stamp, True, text)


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
        self._probe_token = 0
        self._accepted: tuple | None = None
        self._drafts: dict[str, str] = {}
        self._model_drafts: dict[str, str] = {}
        self._form_provider = "deepseek"
        self._build_ui()
        self._load_into_form()

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(16, 14, 16, 14)
        root.setSpacing(10)

        intro = QLabel(
            "选择要用的厂商。密钥只发给这一家，归档盒不提供密钥。"
            "保存不会把文件发出去。要问待定文件，回到预览后再确认。"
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
        self.link_btn = QPushButton("去官网创建密钥")
        self.link_btn.clicked.connect(self._open_key_page)
        self.copy_link_btn = QPushButton("复制官网地址")
        self.copy_link_btn.clicked.connect(self._copy_key_page)
        self.tutorial_btn = QPushButton("查看图文教程")
        self.tutorial_btn.setCheckable(True)
        self.tutorial_btn.toggled.connect(self._toggle_tutorial)
        link_row.addWidget(self.link_btn)
        link_row.addWidget(self.copy_link_btn)
        link_row.addWidget(self.tutorial_btn)
        link_row.addStretch(1)
        root.addLayout(link_row)

        self.tutorial = QWidget()
        tutorial_layout = QVBoxLayout(self.tutorial)
        tutorial_layout.setContentsMargins(0, 0, 0, 0)
        picture_row = QHBoxLayout()
        self._pictures = [
            _PictureStep(1, ""),
            _PictureStep(2, ""),
            _PictureStep(3, ""),
        ]
        for picture in self._pictures:
            picture_row.addWidget(picture)
        tutorial_layout.addLayout(picture_row)
        self.tutorial_note = QLabel("")
        self.tutorial_note.setWordWrap(True)
        self.tutorial_note.setStyleSheet("color:#334155;")
        tutorial_layout.addWidget(self.tutorial_note)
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
        self.btn_skip_ollama = QPushButton("先不使用")
        self.btn_skip_ollama.clicked.connect(self.reject)
        ollama_buttons.addWidget(self.btn_copy_agent)
        ollama_buttons.addWidget(self.btn_show_local)
        ollama_buttons.addWidget(self.btn_skip_ollama)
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

        self.model_pick = QComboBox()
        self.model_pick.setEditable(True)
        self.model_pick.setObjectName("ollamaModel")
        self.model_pick.currentTextChanged.connect(self._invalidate_probe)
        model_row = QHBoxLayout()
        self.model_pick_label = QLabel("要测的模型")
        model_row.addWidget(self.model_pick_label)
        model_row.addWidget(self.model_pick, stretch=1)
        self.model_pick_host = QWidget()
        self.model_pick_host.setLayout(model_row)
        self.model_pick_host.hide()
        root.addWidget(self.model_pick_host)

        self.key_edit = QLineEdit()
        self.key_edit.setEchoMode(QLineEdit.EchoMode.Password)
        self.key_edit.setPlaceholderText("把这一家的 API Key 贴在这里")
        self.key_edit.textChanged.connect(self._invalidate_probe)
        key_row = QHBoxLayout()
        self.key_label = QLabel("API Key")
        key_row.addWidget(self.key_label)
        key_row.addWidget(self.key_edit, stretch=1)
        root.addLayout(key_row)
        self.key_help = QLabel("")
        self.key_help.setWordWrap(True)
        self.key_help.setStyleSheet("color:#334155;")
        root.addWidget(self.key_help)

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

        self.send_note = QLabel(
            "保存只记下这一家的密钥，不会打开「拿不准的文件问联网 AI」。"
            "要问待定文件，回到预览，点「让 AI 帮我分类」。"
            "第一次会说明发给哪一家、会发送哪些信息，确认后才发出。"
        )
        self.send_note.setWordWrap(True)
        self.send_note.setStyleSheet("color:#334155;")
        root.addWidget(self.send_note)

        tip = QLabel(
            "整理、预览和撤销不需要这把密钥。密钥保存在本机应用数据目录，不会上传到归档盒的服务器。"
            "测试失败可以留着密钥重试、换一家，或点取消回去整理。"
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
        buttons.button(QDialogButtonBox.StandardButton.Cancel).setText("先去整理")
        buttons.accepted.connect(self._on_save)
        buttons.rejected.connect(self.reject)
        root.addWidget(buttons)
        self.feedback = install(root, self.status, hide_source=False)

    def _load_into_form(self) -> None:
        provider_id = self._settings.provider_id or "deepseek"
        self._form_provider = provider_id
        if provider_id != "ollama" and self._settings.api_key:
            self._drafts[provider_id] = self._settings.api_key
        if provider_id == "ollama" and self._settings.model:
            self._model_drafts["ollama"] = self._settings.model
        idx = self.provider_combo.findData(provider_id)
        if idx < 0:
            idx = self.provider_combo.findData("deepseek")
        self.provider_combo.blockSignals(True)
        self.provider_combo.setCurrentIndex(max(0, idx))
        self.provider_combo.blockSignals(False)
        self.base_url_edit.setText(self._settings.base_url)
        self.model_edit.setText(self._settings.model)
        self.key_edit.setText(self._drafts.get(provider_id, ""))
        self._fill_model_pick(self._model_drafts.get("ollama") or get_provider("ollama").model)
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
        elif provider_id == "ollama":
            base_url = spec.base_url
            model = self._ollama_model()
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
        self.copy_link_btn.setVisible(bool(spec.key_page_url))
        if spec.key_page_url:
            self.link_btn.setText(f"去 {spec.name} 官网创建密钥")
        self.key_help.setVisible(not ollama)
        if provider_id == "deepseek":
            self.key_help.setText(
                "API 密钥是 DeepSeek 开放平台发给你的一串字符，"
                "用来让归档盒连接你的账号。调用可能计费。"
            )
        elif not ollama:
            self.key_help.setText(
                f"API 密钥是{spec.name}发给你的一串字符，"
                "用来让归档盒连接你的账号。调用可能计费。"
            )
        self.ollama_box.setVisible(ollama)
        self.ollama_buttons.setVisible(ollama)
        self.model_pick_host.setVisible(ollama)
        self.local_details.setVisible(ollama and self.btn_show_local.isChecked())
        if ollama and not self.btn_show_local.isChecked():
            self.local_details.setText(
                f"要测的模型名是「{self._ollama_model()}」。"
                "助手任务里写的也是这一个名字。"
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
        note = _TUTORIAL_NOTES.get(provider_id, "")
        if spec.region_note:
            note = (note + " " + spec.region_note).strip()
        self.tutorial_note.setText(note)
        self.tutorial_note.setVisible(bool(note))
        can_test = self._draft().ready()
        self.btn_test.setEnabled(can_test and not (self._probe and self._probe.isRunning()))

    def _ollama_model(self) -> str:
        text = self.model_pick.currentText().strip()
        return text or get_provider("ollama").model

    def _fill_model_pick(self, current: str, extras: list[str] | None = None) -> None:
        names: list[str] = []
        for name in [current, *(extras or [])]:
            name = (name or "").strip()
            if name and name not in names:
                names.append(name)
        self.model_pick.blockSignals(True)
        self.model_pick.clear()
        for name in names:
            self.model_pick.addItem(name)
        if current:
            self.model_pick.setCurrentText(current)
        self.model_pick.blockSignals(False)

    def _on_provider_changed(self, *_args) -> None:
        previous = self._form_provider
        if previous == "ollama":
            self._model_drafts["ollama"] = self._ollama_model()
        elif previous:
            self._drafts[previous] = self.key_edit.text()
        provider_id = self._selected_id()
        self._form_provider = provider_id
        self.key_edit.blockSignals(True)
        self.key_edit.setText("" if provider_id == "ollama" else self._drafts.get(provider_id, ""))
        self.key_edit.blockSignals(False)
        if provider_id == "custom":
            pass
        elif provider_id == "ollama":
            spec = get_provider(provider_id)
            self.base_url_edit.setText(spec.base_url)
            self._fill_model_pick(self._model_drafts.get("ollama") or spec.model)
        else:
            spec = get_provider(provider_id)
            self.base_url_edit.setText(spec.base_url)
            self.model_edit.setText(spec.model)
        self._sync_provider_ui()
        self._invalidate_probe()

    def _invalidate_probe(self, *_args) -> None:
        self._probe_token += 1
        self._accepted = None
        self._btn_save.setVisible(False)
        self.status.setText("")
        running = self._probe is not None and self._probe.isRunning()
        self.btn_test.setEnabled(self._draft().ready() and not running)

    def _toggle_tutorial(self, checked: bool) -> None:
        self.tutorial.setVisible(checked)

    def _toggle_advanced(self, checked: bool) -> None:
        self.advanced.setVisible(checked)

    def _toggle_local_details(self, checked: bool) -> None:
        show = checked and self._selected_id() == "ollama"
        self.local_details.setVisible(show)
        if not show:
            return
        spec = get_provider("ollama")
        try:
            names = list_ollama_models(spec.base_url, timeout=2)
        except AiStop as exc:
            self.local_details.setText(str(exc) + f"\n地址 {spec.base_url}")
            return
        self._fill_model_pick(self._ollama_model(), names)
        shown = "、".join(names) if names else "（还没有已安装的模型）"
        self.local_details.setText(
            f"地址 {spec.base_url}\n已安装：{shown}\n"
            f"这次要测的模型名是「{self._ollama_model()}」。"
        )

    def _open_key_page(self) -> None:
        url = get_provider(self._selected_id()).key_page_url
        if not url:
            return
        QDesktopServices.openUrl(QUrl(url))
        self.status.setText("如果网页没打开，点「复制官网地址」。也可以点「先去整理」。")

    def _copy_key_page(self) -> None:
        url = get_provider(self._selected_id()).key_page_url
        if not url:
            return
        QGuiApplication.clipboard().setText(url)
        self.status.setText("已复制官网地址。打不开时贴到浏览器；也可以点「先去整理」。")
        self.feedback.reflect(self.status.text())

    def _copy_agent_prompt(self) -> None:
        prompt = ollama_agent_prompt(self._ollama_model())
        QGuiApplication.clipboard().setText(prompt)
        self.status.setText(
            f"已复制。模型名是「{self._ollama_model()}」。贴给 WorkBuddy 或同类助手。"
        )
        self.feedback.reflect(self.status.text())

    def _apply_detected(self, detected) -> None:
        idx = self.provider_combo.findData(detected.provider_id)
        if idx < 0:
            idx = self.provider_combo.findData("custom")
        if detected.api_key and detected.provider_id != "ollama":
            self._drafts[detected.provider_id] = detected.api_key
        self.provider_combo.setCurrentIndex(max(0, idx))
        if detected.provider_id == "custom":
            self.base_url_edit.setText(detected.base_url)
            self.model_edit.setText(detected.model)
        if detected.api_key and self._selected_id() != "ollama":
            self.key_edit.setText(detected.api_key)

    def _on_detect(self) -> None:
        text = self.paste_edit.toPlainText().strip()
        if not text:
            text = self.key_edit.text().strip() or self.base_url_edit.text().strip()
        detected = detect_from_paste(text)
        note = f"识别结果：{detected.provider_name}。"
        if detected.notes:
            note += " " + " ".join(detected.notes)
        # 普通 sk- 没有地址、也没有厂商前缀时，仍归当前选择，不改判成 DeepSeek。
        if detected.confidence == "default":
            if detected.api_key and self._selected_id() != "ollama":
                self.key_edit.setText(detected.api_key)
            note = "没有识别出另一家，仍按当前选择处理。"
            if detected.api_key:
                note += "密钥已留在当前这一家的输入框。"
            self._invalidate_probe()
            self.status.setText(note)
            self.feedback.reflect(note)
            return
        if detected.provider_id != self._selected_id():
            answer = QMessageBox.question(
                self,
                "联网 AI",
                f"这段内容识别成「{detected.provider_name}」。\n"
                f"接口：{detected.base_url}\n模型：{detected.model}\n\n"
                "要改用这一家吗？",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No,
            )
            if answer != QMessageBox.StandardButton.Yes:
                self.status.setText(note + " 没有切换。")
                self.feedback.reflect(self.status.text())
                return
        self._apply_detected(detected)
        self._sync_provider_ui(keep_custom_fields=True)
        self._invalidate_probe()
        self.status.setText(note)
        self.feedback.reflect(note)

    def _on_test(self) -> None:
        draft = self._draft()
        if not draft.ready():
            self.status.setText("先选择厂商并填入这一家的密钥。")
            self.feedback.reflect(self.status.text())
            return
        if self._probe is not None and self._probe.isRunning():
            return
        self._probe_token += 1
        token = self._probe_token
        stamp = self._stamp()
        self._accepted = None
        self._btn_save.setVisible(False)
        self.btn_test.setEnabled(False)
        self.status.setText("正在测试…")
        self._probe = _ProbeThread(draft, token, stamp, self)
        self._probe.finished_with.connect(self._on_probe_done)
        self._probe.start()

    def _on_probe_done(self, token: int, stamp: object, ok: bool, detail: str) -> None:
        self.btn_test.setEnabled(self._draft().ready())
        if token != self._probe_token or tuple(stamp) != self._stamp():
            return
        if ok and not str(detail or "").strip():
            ok = False
            detail = "接口有响应，但没有有效内容。请再测一次。"
        if not ok:
            keep = "输入还在。可以再测一次、换一家，或点取消回去整理。"
            text = f"{detail} {keep}".strip()
            self.status.setText(text)
            self.feedback.reflect(text)
            self._btn_save.setVisible(False)
            self._accepted = None
            return
        self._accepted = tuple(stamp)
        if self._selected_id() == "ollama":
            text = f"本机 Ollama 可以访问。模型「{self._ollama_model()}」返回了内容。"
        else:
            text = "密钥可用"
        self.status.setText(text)
        self.feedback.reflect(text)
        self._btn_save.setVisible(True)

    def _on_save(self) -> None:
        draft = self._draft()
        if self._accepted != self._stamp():
            self.feedback.reflect("先点测试连接。通了才能保存。")
            QMessageBox.warning(self, "联网 AI", "先点测试连接。通了才能保存。")
            return
        if draft.provider_id != "custom" and (not draft.base_url or not draft.model):
            apply_provider_defaults(draft, draft.provider_id)
        self._settings.provider_id = draft.provider_id
        self._settings.base_url = draft.base_url
        self._settings.model = draft.model
        self._settings.api_key = draft.api_key
        # 保存密钥不等于同意把文件发给这一家。开关留在整理页，默认关。
        self._settings.enabled = False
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
