"""联网 AI：先选厂商，再贴这一家的密钥。选中哪一家，密钥就归哪一家。"""

from __future__ import annotations

from PySide6.QtCore import Qt, QThread, QTimer, QUrl, Signal
from PySide6.QtGui import QDesktopServices, QGuiApplication
from PySide6.QtWidgets import (
    QDialog,
    QDialogButtonBox,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QPlainTextEdit,
    QScrollArea,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from operation_feedback import install
from fit_combo import FitComboBox as QComboBox
from ai_fallback import (
    AiSettings,
    AiStop,
    detect_from_paste,
    endpoint_binding,
    endpoint_identity,
    get_provider,
    is_official_base,
    list_ollama_models,
    loopback_host,
    normalize_base_url,
    ollama_agent_prompt,
    probe_settings,
    provider_choices,
    save_settings,
    upgrade_retired_preset,
)

OLLAMA_AGENT_PROMPT = ollama_agent_prompt(get_provider("ollama").model)

_TUTORIAL_NOTES = {
    "deepseek": (
        "官网打不开：点「复制官网地址」，贴到浏览器再试；也可以点「先去整理」。"
        "余额不足时打开 https://platform.deepseek.com/top_up 。"
        "测试失败后，已经填写的内容会留着，可以改完再测。"
    ),
}

_TUTORIALS = {
    "deepseek": (
        "登录开放平台：用浏览器打开 platform.deepseek.com 并登录。",
        "点 API Keys 创建：登录后在左侧找到 API Keys，点 Create new API key。",
        "复制密钥：复制刚生成的那一串字符。",
        "回归档盒粘贴并测试：贴进下面的 API Key 框，点「测试连接」。出现「密钥可用」后再保存。",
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


class _StepList(QWidget):
    """纵向步骤。每一步单独换行，缩窄窗口时文字仍完整。"""

    def __init__(self, parent=None):
        super().__init__(parent)
        self._layout = QVBoxLayout(self)
        self._layout.setContentsMargins(0, 0, 0, 0)
        self._layout.setSpacing(8)
        self.labels: list[QLabel] = []

    def set_steps(self, steps: tuple[str, ...] | list[str]) -> None:
        while self._layout.count():
            item = self._layout.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.deleteLater()
        self.labels = []
        for index, text in enumerate(steps, start=1):
            label = QLabel(f"{index}. {text}")
            label.setObjectName("tutorialStep")
            label.setWordWrap(True)
            label.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Minimum)
            label.setStyleSheet(
                "color:palette(text); background:palette(alternate-base); border:1px solid palette(mid);"
                "border-radius:8px; padding:10px 12px;"
            )
            self._layout.addWidget(label)
            self.labels.append(label)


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
        self._fitting = False
        self.setWindowTitle("联网 AI")
        self.setMinimumWidth(560)
        self.resize(720, 640)
        self._settings = AiSettings(
            base_url=settings.base_url,
            model=settings.model,
            api_key=settings.api_key,
            enabled=settings.enabled,
            provider_id=settings.provider_id,
            setup_dismissed=settings.setup_dismissed,
            binding_id=settings.binding_id,
            binding_ok=settings.binding_ok,
        )
        self._probe: _ProbeThread | None = None
        self._probe_token = 0
        self._accepted: tuple | None = None
        self._bundles: dict[str, tuple[str, str, str]] = {}
        # 同一厂商内按规范化接口记住各自的一套凭据。
        self._bindings: dict[str, str] = {}
        self._form_binding = ""
        self._form_provider = "deepseek"
        self._migrating = False
        self._closed = False
        self._ollama_address_shown = False
        self._repair_binding = not settings.binding_ok
        self._build_ui()
        self._load_into_form()

    def _build_ui(self) -> None:
        outer = QVBoxLayout(self)
        outer.setContentsMargins(16, 14, 16, 14)
        outer.setSpacing(10)
        self._body = QWidget()
        self._body.setSizePolicy(
            QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Minimum)
        root = QVBoxLayout(self._body)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(10)

        intro = QLabel(
            "选择要用的厂商。密钥只发给这一家，归档盒不提供密钥。"
            "保存不会把文件发出去。要问待定文件，回到预览后再确认。"
        )
        intro.setWordWrap(True)
        intro.setStyleSheet("color:palette(window-text);")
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

        self.link_btn = QPushButton("去官网创建密钥")
        self.link_btn.clicked.connect(self._open_key_page)
        self.copy_link_btn = QPushButton("复制官网地址")
        self.copy_link_btn.clicked.connect(self._copy_key_page)
        self.tutorial_btn = QPushButton("查看图文教程")
        self.tutorial_btn.setCheckable(True)
        self.tutorial_btn.toggled.connect(self._toggle_tutorial)
        for button in (self.link_btn, self.copy_link_btn, self.tutorial_btn):
            button.setMinimumHeight(32)
        link_box = QVBoxLayout()
        link_box.setSpacing(6)
        link_top = QHBoxLayout()
        link_top.addWidget(self.link_btn)
        link_top.addStretch(1)
        link_bottom = QHBoxLayout()
        link_bottom.addWidget(self.copy_link_btn)
        link_bottom.addWidget(self.tutorial_btn)
        link_bottom.addStretch(1)
        link_box.addLayout(link_top)
        link_box.addLayout(link_bottom)
        root.addLayout(link_box)

        self.tutorial = QWidget()
        tutorial_layout = QVBoxLayout(self.tutorial)
        tutorial_layout.setContentsMargins(0, 0, 0, 0)
        tutorial_layout.setSpacing(8)
        self.tutorial_steps = _StepList()
        tutorial_layout.addWidget(self.tutorial_steps)
        self.tutorial_note = QLabel("")
        self.tutorial_note.setWordWrap(True)
        self.tutorial_note.setStyleSheet("color:palette(window-text);")
        tutorial_layout.addWidget(self.tutorial_note)
        self.tutorial.hide()
        root.addWidget(self.tutorial)

        self.ollama_box = QLabel()
        self.ollama_box.setWordWrap(True)
        self.ollama_box.setStyleSheet("color:palette(window-text);")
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
        self.local_details.setStyleSheet("color:palette(placeholder-text);")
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
        self.key_edit.textChanged.connect(self._on_key_changed)
        key_row = QHBoxLayout()
        self.key_label = QLabel("API Key")
        key_row.addWidget(self.key_label)
        key_row.addWidget(self.key_edit, stretch=1)
        root.addLayout(key_row)
        self.key_help = QLabel("")
        self.key_help.setWordWrap(True)
        self.key_help.setStyleSheet("color:palette(window-text);")
        root.addWidget(self.key_help)

        self.base_url_edit = QLineEdit()
        self.base_url_edit.setPlaceholderText("https://api.example.com/v1")
        self.base_url_edit.textChanged.connect(self._on_address_changed)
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

        self.migrate_note = QLabel("")
        self.migrate_note.setWordWrap(True)
        self.migrate_note.setStyleSheet("color:palette(link-visited);")
        self.migrate_note.hide()
        root.addWidget(self.migrate_note)
        self.migrate_btn = QPushButton("改记为自定义")
        self.migrate_btn.clicked.connect(self._confirm_migrate_custom)
        self.migrate_btn.hide()
        root.addWidget(self.migrate_btn, alignment=Qt.AlignmentFlag.AlignLeft)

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
        self.send_note.setStyleSheet("color:palette(window-text);")
        root.addWidget(self.send_note)

        tip = QLabel(
            "整理、预览和撤销不需要这把密钥。密钥保存在本机应用数据目录，不会上传到归档盒的服务器。"
            "测试失败可以留着密钥重试、换一家，或点取消回去整理。"
        )
        tip.setWordWrap(True)
        tip.setStyleSheet("color:palette(placeholder-text);font-size:12px;")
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
        self._buttons = buttons
        self._scroll = QScrollArea()
        self._scroll.setWidgetResizable(True)
        self._scroll.setFrameShape(QFrame.Shape.NoFrame)
        self._scroll.setHorizontalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self._scroll.setWidget(self._body)
        outer.addWidget(self._scroll, stretch=1)
        outer.addWidget(buttons)
        self.feedback = install(outer, self.status, hide_source=False)

    def _load_into_form(self) -> None:
        provider_id = self._settings.provider_id or "deepseek"
        self._form_provider = provider_id
        bundle = self._bundle_from_settings(self._settings)
        self._bundles[provider_id] = bundle
        binding = endpoint_binding(provider_id, bundle[0])
        if binding and bundle[2]:
            self._bindings[binding] = bundle[2]
        idx = self.provider_combo.findData(provider_id)
        if idx < 0:
            idx = self.provider_combo.findData("deepseek")
        self.provider_combo.blockSignals(True)
        self.provider_combo.setCurrentIndex(max(0, idx))
        self.provider_combo.blockSignals(False)
        self._apply_bundle(provider_id)
        self._sync_provider_ui(keep_custom_fields=True)
        self._invalidate_probe()

    def _bundle_from_settings(self, settings: AiSettings) -> tuple[str, str, str]:
        """把已保存的一套原样装回表单；只有本地连接缺地址时才补回环地址。"""
        provider_id = settings.provider_id or "deepseek"
        spec = get_provider(provider_id)
        url = normalize_base_url(settings.base_url)
        model = (settings.model or "").strip()
        # 绑定核对失败时，旧凭据不能继续填回表单；必须重新输入并重新测试。
        key = (settings.api_key or "") if settings.binding_ok else ""
        if provider_id == "ollama":
            # 地址原样保留：明确清空的本机地址在表单里继续为空，不自动补回。
            return url, model or spec.model, ""
        if provider_id != "custom" and url and is_official_base(provider_id, url):
            model = upgrade_retired_preset(provider_id, url, model) or model
        return url, model, key

    def _capture_form(self, provider_id: str) -> None:
        """离开这一家时，把地址、模型和密钥收成一套。空的地址保持为空。"""
        if not provider_id:
            return
        spec = get_provider(provider_id)
        if provider_id == "ollama":
            url = normalize_base_url(self.base_url_edit.text())
            self._bundles[provider_id] = (url, self._ollama_model(), "")
            return
        url = normalize_base_url(self.base_url_edit.text())
        model = self.model_edit.text().strip()
        key = self.key_edit.text()
        if provider_id != "custom" and url and is_official_base(provider_id, url):
            model = upgrade_retired_preset(provider_id, url, model) or model
        self._bundles[provider_id] = (url, model, key)
        binding = endpoint_binding(provider_id, url)
        if binding:
            self._bindings[binding] = key

    def _apply_bundle(self, provider_id: str) -> None:
        spec = get_provider(provider_id)
        bundle = self._bundles.get(provider_id)
        self.base_url_edit.blockSignals(True)
        self.model_edit.blockSignals(True)
        self.key_edit.blockSignals(True)
        try:
            if provider_id == "ollama":
                if bundle is not None:
                    # 已有套装（包括明确清空的空地址）原样装回，不补默认。
                    model = bundle[1]
                    url = bundle[0]
                else:
                    # 首次选中才补本机默认地址。
                    model = spec.model
                    url = spec.base_url
                self.base_url_edit.setText(url)
                self._fill_model_pick(model or spec.model)
                self.key_edit.clear()
            elif bundle is not None:
                self.base_url_edit.setText(bundle[0])
                self.model_edit.setText(bundle[1])
                self.key_edit.setText(bundle[2])
            elif provider_id == "custom":
                self.base_url_edit.clear()
                self.model_edit.clear()
                self.key_edit.clear()
            else:
                self.base_url_edit.setText(spec.base_url)
                self.model_edit.setText(spec.model)
                self.key_edit.clear()
        finally:
            self.base_url_edit.blockSignals(False)
            self.model_edit.blockSignals(False)
            self.key_edit.blockSignals(False)
        self._form_binding = endpoint_binding(
            provider_id, self.base_url_edit.text())
        if self._form_binding and self.key_edit.text():
            self._bindings[self._form_binding] = self.key_edit.text()

    def _explicit_custom_address(self) -> bool:
        """厂商记的是预设，但地址不是这家的官方接口。"""
        provider_id = self._selected_id()
        if provider_id in ("custom", "ollama"):
            return False
        url = normalize_base_url(self.base_url_edit.text())
        return bool(url) and not is_official_base(provider_id, url)

    def _selected_id(self) -> str:
        return str(self.provider_combo.currentData() or "deepseek")

    def _draft(self) -> AiSettings:
        provider_id = self._selected_id()
        spec = get_provider(provider_id)
        if provider_id == "ollama":
            base_url = normalize_base_url(self.base_url_edit.text())
            model = self._ollama_model()
            api_key = ""
        else:
            base_url = normalize_base_url(self.base_url_edit.text())
            model = self.model_edit.text().strip()
            api_key = self.key_edit.text().strip()
            if provider_id != "custom" and base_url and is_official_base(
                    provider_id, base_url):
                model = upgrade_retired_preset(
                    provider_id, base_url, model) or model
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
        # 地址、模型、密钥已经按厂商收成草稿，这里不再用另一家的输入填空。
        _ = keep_custom_fields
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
        explicit = self._explicit_custom_address()
        repair = self._repair_binding
        # 地址被明确清空时，输入框必须留在界面上能直接重填；
        # 切出再切回也不能把它藏起来。本机模型用选择器，模型框不随空地址出现。
        address_empty = not normalize_base_url(self.base_url_edit.text())
        show_url = (
            custom or explicit or repair or address_empty
            or (ollama and getattr(self, "_ollama_address_shown", False))
        )
        show_model = (
            custom or explicit or repair
            or (address_empty and not ollama)
        )
        self.url_label.setVisible(show_url)
        self.base_url_edit.setVisible(show_url)
        self.model_label.setVisible(show_model)
        self.model_edit.setVisible(show_model)
        self.migrate_btn.setVisible(explicit and not repair)
        self.migrate_note.setVisible(
            explicit or repair or (address_empty and not ollama))
        if repair:
            self.migrate_note.setText(
                "原配置的接口地址或凭据绑定无法核对，已暂停联网使用。"
                "请重新填写地址、模型和密钥，测试通过后再保存；"
                "离线整理不受影响。"
            )
        elif explicit:
            self.migrate_note.setText(
                f"这个地址不是{spec.name}的官方接口。"
                "测试和分类会把密钥发往这里，不会改发到官方地址。"
                "要改记成「自定义 OpenAI 兼容」，点「改记为自定义」。"
            )
        elif address_empty and not ollama:
            self.migrate_note.setText(
                "接口地址已清空。请重新填写接口地址、模型和密钥，"
                "测试通过后再保存；离线整理不受影响。"
            )
        captions = _TUTORIALS.get(provider_id, _TUTORIALS["custom"])
        self.tutorial_steps.set_steps(captions)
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
        if not self._migrating:
            self._capture_form(previous)
        self._migrating = False
        provider_id = self._selected_id()
        if provider_id != "ollama":
            self._ollama_address_shown = False
        self._form_provider = provider_id
        self._apply_bundle(provider_id)
        self._sync_provider_ui()
        self._invalidate_probe()

    @staticmethod
    def _endpoint_display(url: str) -> str:
        """对话框里只展示规范化端点，绝不原样回显可能带账号信息的写法。"""
        return endpoint_identity(url) or "（地址无效或不完整）"

    def _confirm_migrate_custom(self) -> None:
        """旧配置的地址不是官方接口时，只有点了确认才改记为自定义。"""
        provider_id = self._selected_id()
        if not self._explicit_custom_address():
            return
        url = normalize_base_url(self.base_url_edit.text())
        model = self.model_edit.text().strip()
        key = self.key_edit.text()
        spec = get_provider(provider_id)
        answer = QMessageBox.question(
            self,
            "联网 AI",
            f"现在的厂商是「{spec.name}」，接口地址是：\n"
            f"{self._endpoint_display(url)}\n\n"
            "改记为「自定义 OpenAI 兼容」后，地址、模型和密钥仍是这一套，"
            "不会改发到官方地址。",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if answer != QMessageBox.StandardButton.Yes:
            self.status.setText("没有改记。密钥仍发往当前这个地址。")
            self.feedback.reflect(self.status.text())
            return
        self._bundles["custom"] = (url, model, key)
        self._bundles.pop(provider_id, None)
        self._migrating = True
        idx = self.provider_combo.findData("custom")
        self.provider_combo.setCurrentIndex(max(0, idx))
        self.status.setText("已改记为自定义。地址、模型和密钥还是原来的一套。")
        self.feedback.reflect(self.status.text())

    def _on_key_changed(self, *_args) -> None:
        """同一接口下用户改了密钥，也更新这套绑定，包括主动清空。"""
        if self._form_binding:
            self._bindings[self._form_binding] = self.key_edit.text()
        self._invalidate_probe()

    def _on_address_changed(self, *_args) -> None:
        """换到不同接口时不能把上一套密钥带过去。

        只有规范化后完全一致（协议、主机、有效端口、服务路径）才沿用；
        明确等价的写法不清空，改主机、端口、路径或协议则重新绑定。
        """
        provider_id = self._selected_id()
        if provider_id == "ollama":
            if not normalize_base_url(self.base_url_edit.text()):
                # 本机地址被清空当下就把输入框亮出来，关闭期间重填也不会被藏。
                self._ollama_address_shown = True
                self._sync_provider_ui()
        else:
            new_binding = endpoint_binding(
                provider_id, self.base_url_edit.text())
            if new_binding != self._form_binding:
                old_binding = self._form_binding
                key = self.key_edit.text()
                if old_binding:
                    self._bindings[old_binding] = key
                # 新接口只能取它自己记录过的密钥；空地址上的旧密钥不跟随。
                key = self._bindings.get(new_binding, "")
                if key != self.key_edit.text():
                    self.key_edit.blockSignals(True)
                    self.key_edit.setText(key)
                    self.key_edit.blockSignals(False)
                self._form_binding = new_binding
                if new_binding:
                    self._bindings[new_binding] = key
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
        self._fit_window()
        QTimer.singleShot(0, self._fit_window)

    def showEvent(self, event) -> None:
        super().showEvent(event)
        self._fit_window()
        QTimer.singleShot(0, self._fit_window)

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        if self._fitting or not getattr(self, "_body", None):
            return
        old = event.oldSize()
        if old.width() < 0 or old.width() == event.size().width():
            return
        self._fit_window()

    def _fit_body(self) -> int:
        """按当前可视宽度把每一步撑到完整换行高度，避免文字被压成一行。"""
        layout = self._body.layout()
        width = self._scroll.viewport().width()
        if width <= 0:
            margins = self.layout().contentsMargins()
            width = self.width() - margins.left() - margins.right()
        if layout is None or width <= 0:
            return self._body.sizeHint().height()
        if layout.hasHeightForWidth():
            height = layout.totalHeightForWidth(width)
        else:
            height = layout.sizeHint().height()
        if self._body.minimumHeight() != height:
            self._body.setMinimumHeight(height)
        return height

    def _fit_window(self) -> None:
        """保持当前宽度，把窗口加高到能放下步骤、输入框和按钮。"""
        if self._fitting or not getattr(self, "_body", None):
            return
        width = max(self.width(), self.minimumWidth())
        screen = self.screen() or QGuiApplication.primaryScreen()
        available = screen.availableGeometry() if screen is not None else None
        frame_h = self.frameGeometry().height() - self.height()
        if frame_h < 0:
            frame_h = 0
        if available is not None:
            width = min(width, max(self.minimumWidth(), available.width() - 16))
        self._fitting = True
        if self.width() != width:
            self.resize(width, self.height())
        body_h = self._fit_body()
        margins = self.layout().contentsMargins()
        spacing = self.layout().spacing()
        buttons_h = self._buttons.sizeHint().height()
        feedback_h = (
            self.feedback.sizeHint().height() if self.feedback.isVisible() else 0)
        wanted = (
            body_h + buttons_h + feedback_h
            + margins.top() + margins.bottom()
            + spacing * 2
        )
        if available is not None:
            wanted = min(wanted, max(360, available.height() - frame_h - 8))
        if abs(self.height() - wanted) > 2 or self.width() != width:
            self.resize(width, wanted)
        self._fitting = False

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

    def _detected_values(self, detected) -> tuple[str, str, str, str]:
        idx = self.provider_combo.findData(detected.provider_id)
        if idx < 0:
            idx = self.provider_combo.findData("custom")
        provider_id = str(self.provider_combo.itemData(max(0, idx)) or "custom")
        spec = get_provider(provider_id)
        url = normalize_base_url(detected.base_url) or spec.base_url
        model = (detected.model or "").strip() or spec.model
        key = detected.api_key or ""
        return provider_id, url, model, key

    def _apply_detected(self, detected) -> None:
        provider_id, url, model, key = self._detected_values(detected)
        spec = get_provider(provider_id)
        if provider_id == "ollama":
            self._bundles[provider_id] = (spec.base_url, model or spec.model, "")
        else:
            self._bundles[provider_id] = (url, model, key)
        idx = self.provider_combo.findData(provider_id)
        if idx < 0:
            idx = self.provider_combo.findData("custom")
        self.provider_combo.setCurrentIndex(max(0, idx))
        if self._selected_id() == provider_id:
            self._apply_bundle(provider_id)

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
        target_provider, target_url, target_model, target_key = (
            self._detected_values(detected))
        current_provider = self._selected_id()
        current_binding = endpoint_binding(
            current_provider, normalize_base_url(self.base_url_edit.text()))
        target_binding = endpoint_binding(target_provider, target_url)
        provider_changed = target_provider != current_provider
        endpoint_changed = target_binding != current_binding
        existing_key = self.key_edit.text().strip()
        key_in_play = bool(
            target_key or (existing_key and not provider_changed))
        if provider_changed or (endpoint_changed and key_in_play):
            lines = [
                f"这段内容识别成「{detected.provider_name}」。",
                f"接口：{self._endpoint_display(target_url)}",
                f"模型：{target_model}",
            ]
            if endpoint_changed:
                lines.append(
                    "这会改用另一个接口地址。当前这把密钥只会发往这个新地址，"
                    "测试通过后才能保存。")
            lines.append("要按这个结果改吗？")
            answer = QMessageBox.question(
                self,
                "联网 AI",
                "\n".join(lines),
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No,
            )
            if answer != QMessageBox.StandardButton.Yes:
                self.status.setText(
                    note + (" 没有切换。" if provider_changed else " 没有改绑。"))
                self.feedback.reflect(self.status.text())
                return
        self._apply_detected(detected)
        self._sync_provider_ui(keep_custom_fields=True)
        self._invalidate_probe()
        self.status.setText(note)
        self.feedback.reflect(note)

    def _on_test(self) -> None:
        if self._closed:
            return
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

    def _probe_still_busy(self, finished_token) -> bool:
        """迟到回包后，是否还有另一轮更新的测试在跑。"""
        probe = self._probe
        if probe is None or not probe.isRunning():
            return False
        # 正在结束的就是发出这次回包的线程（同一 token），不算“还在跑”；
        # 只有被新一轮测试替换掉的线程才算忙，且它仍在运行时保持禁用。
        return getattr(probe, "_token", None) != finished_token

    def _on_probe_done(self, token: int, stamp: object, ok: bool, detail: str) -> None:
        # 窗口已取消/关闭，或草稿已经改动：这次回包不再动任何状态。
        if self._closed:
            return
        if token != self._probe_token or tuple(stamp) != self._stamp():
            # 仍核对 token/草稿才决定是否恢复按钮：没有更新的测试在跑时
            # 按当前草稿恢复，更新的测试在跑时保持禁用，他人迟到不覆盖新结果。
            self.btn_test.setEnabled(
                self._draft().ready() and not self._probe_still_busy(token))
            return
        self.btn_test.setEnabled(self._draft().ready())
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
        if self._closed:
            return
        if self._accepted != self._stamp() or not draft.ready():
            self.feedback.reflect("先点测试连接。通了才能保存。")
            QMessageBox.warning(self, "联网 AI", "先点测试连接。通了才能保存。")
            return
        self._settings.provider_id = draft.provider_id
        self._settings.base_url = draft.base_url
        self._settings.model = draft.model
        self._settings.api_key = draft.api_key
        self._settings.binding_id = endpoint_binding(
            draft.provider_id, draft.base_url)
        self._settings.binding_ok = True
        # 保存密钥不等于同意把文件发给这一家。开关留在整理页，默认关。
        self._settings.enabled = False
        self._settings.setup_dismissed = True
        try:
            save_settings(self._settings)
        except OSError as exc:
            self.feedback.reflect(f"设置没能保存到磁盘：{exc}")
            QMessageBox.warning(self, "联网 AI", f"设置没能保存到磁盘：\n{exc}")
            return
        self._closed = True
        self._probe_token += 1
        self.accept()

    def result_settings(self) -> AiSettings:
        return self._settings

    def closeEvent(self, event) -> None:
        # 关窗和取消一样：让还在路上的测试结果失效，不再改状态。
        self._closed = True
        self._probe_token += 1
        self._accepted = None
        self._btn_save.setVisible(False)
        if self._probe is not None and self._probe.isRunning():
            self._probe.requestInterruption()
        super().closeEvent(event)

    def reject(self) -> None:
        self._closed = True
        self._probe_token += 1
        self._accepted = None
        self._btn_save.setVisible(False)
        if self._probe is not None and self._probe.isRunning():
            self._probe.requestInterruption()
        super().reject()
