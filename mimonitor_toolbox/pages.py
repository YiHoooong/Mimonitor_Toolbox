"""页面构建 mixin。

宿主需提供 settings、ADB/连接状态、状态信号，以及显示器控制、设备连接和
页面刷新槽函数。这里仅创建控件、布局和信号连接，不拥有设备生命周期。
"""

import sys

from PyQt6.QtCore import QSize, QTime, QUrl, Qt, QTimer
from PyQt6.QtGui import QColor, QDesktopServices, QFontMetrics
from PyQt6.QtWidgets import (
    QFrame,
    QGraphicsOpacityEffect,
    QGridLayout,
    QHBoxLayout,
    QListWidgetItem,
    QPlainTextEdit,
    QSizePolicy,
    QSystemTrayIcon,
    QVBoxLayout,
    QWidget,
)
from qfluentwidgets import (
    BodyLabel,
    CaptionLabel,
    CheckBox,
    ComboBox,
    FluentIcon as FIF,
    IconWidget,
    LineEdit,
    MessageBox,
    PrimaryPushButton,
    PushButton,
    ScrollArea,
    SimpleCardWidget,
    SubtitleLabel,
    SwitchButton,
    TitleLabel,
    ToggleButton,
)

from .core import (
    ADJUSTABLE_HOTKEY_PARAMS,
    HOTKEY_KEYS,
    HOTKEY_MODIFIERS,
    MEMC_OPTIONS,
    MEMC_SETTINGS_KEY,
    SOUND_OUTPUT_OPTIONS,
    SOUND_OUTPUT_SETTINGS_KEY,
    format_connection_mode_label,
    load_settings,
    normalize_connection_mode,
    update_settings,
)
from .network_scan import enumerate_windows_adapter_addresses
from .program320_ui import PROGRAM320_HOTKEY_ACTIONS, Program320Card
from . import presets as _presets_module
from .presets import (
    BASELINE_PRESET_ID,
    PRESET_OPTION_GROUPS,
    TRAY_PRESET_LIMIT,
    can_enable_tray_preset,
    filter_values_by_preset_options,
    find_preset,
    new_id,
    normalize_preset_options,
    normalize_tray_preset_ids,
    preset_sound_output_label,
    setting_option_group,
    unique_name,
)
from .updater import RELEASES_PAGE_URL, get_app_version, parse_semver
from .windows import list_windows_displays
from .widgets import (
    TRAY_ROW_HEIGHT,
    AddPresetCard,
    AddTaskCard,
    AutoTaskCard,
    AutoTaskOptionsDialog,
    ConnectionModeDialog,
    FlowContainer,
    LdAutoSettingsDialog,
    NoWheelSlider,
    PageScrollSlider,
    PresetCard,
    PresetNameDialog,
    PresetOptionsDialog,
    RefreshableComboBox,
    ScanSettingsDialog,
    TrayItemList,
    apply_theme_mode,
    warning_hint_style,
)

# 有预设生效时两个「记忆」暂停的原因说明。
MEMORY_TAKEOVER_HINT = "使用预设时由预设接管"


# 行高常量（TRAY_ROW_HEIGHT）由 widgets.TrayRowDelegate 拥有，这里只定义可见行数上限
TRAY_VISIBLE_ROWS = 8

# 关掉「快捷键松手后生效」开关时，倒计时时长那一行降到这个透明度
# （对齐 macOS 版 ToolsView 的 .opacity(0.4)）
COUNTDOWN_DISABLED_OPACITY = 0.4


def _filter_hdr_picture_values(raw_hdr_values, options):
    """过滤预设中的 HDR 画面参数；若 `picture` 大项关闭或格式无效则返回空字典。"""
    fn = getattr(_presets_module, "filter_hdr_picture_values", None)
    if callable(fn):
        return fn(raw_hdr_values, options)
    if not options.get("picture", True) or not isinstance(raw_hdr_values, dict):
        return {}
    return {
        key: val
        for key, val in raw_hdr_values.items()
        if setting_option_group(key) == "picture"
    }


class PagesMixin:
    def setup_ui(self):
        self.home_page = self._make_home_page()
        self.picture_page = self._make_picture_page()
        self.game_page = self._make_game_page()
        self.source_page = self._make_source_page()
        self.light_page = self._make_light_page()
        self.tray_page = self._make_tray_page()
        self.preset_page = self._make_preset_page()
        self.auto_task_page = self._make_auto_task_page()
        self.tools_page = self._make_tools_page()
        self.remote_page = self._make_remote_page()

        self.home_page.setObjectName("homePage")
        self.picture_page.setObjectName("picturePage")
        self.game_page.setObjectName("gamePage")
        self.source_page.setObjectName("sourcePage")
        self.light_page.setObjectName("lightPage")
        self.tray_page.setObjectName("trayPage")
        self.preset_page.setObjectName("presetPage")
        self.auto_task_page.setObjectName("autoTaskPage")
        self.tools_page.setObjectName("toolsPage")
        self.remote_page.setObjectName("remotePage")

        # Add routes
        self.addSubInterface(self.home_page, FIF.HOME, "主页 & 连接")
        self.addSubInterface(self.picture_page, FIF.PALETTE, "画面设置")
        self.addSubInterface(self.game_page, FIF.GAME, "游戏模式")
        self.addSubInterface(self.source_page, FIF.SYNC, "信号源与音频")
        self.addSubInterface(self.light_page, FIF.BRIGHTNESS, "屏幕灯")
        self.addSubInterface(self.tray_page, FIF.MENU, "托盘菜单")
        self.addSubInterface(self.preset_page, FIF.SAVE, "预设模式")
        self.addSubInterface(self.auto_task_page, FIF.CALENDAR, "自动任务")
        self.addSubInterface(self.tools_page, FIF.DEVELOPER_TOOLS, "工具与设置")
        self.addSubInterface(self.remote_page, FIF.TILES, "遥控器")

        # Hide return (back) button
        self.navigationInterface.setReturnButtonVisible(False)

    def _update_connection_mode_button(self, mode=None):
        btn = getattr(self, "conn_mode_btn", None)
        if btn is None:
            return
        if mode is None:
            mode = getattr(getattr(self, "adb", None), "connection_mode", None)
            if mode is None:
                mode = load_settings().get("connection_mode")
        normalized = normalize_connection_mode(mode)
        btn.setText(f"连接模式: {format_connection_mode_label(normalized)}")

    def _open_connection_mode_dialog(self):
        current = getattr(getattr(self, "adb", None), "connection_mode", None)
        if current is None:
            current = load_settings().get("connection_mode")
        dialog = ConnectionModeDialog(current, self)
        try:
            if not dialog.exec():
                return
            chosen = dialog.selected_mode()
        finally:
            dialog.deleteLater()
        setter = getattr(self, "set_connection_mode", None)
        if callable(setter):
            setter(chosen)
        else:
            update_settings({"connection_mode": chosen})
            self._update_connection_mode_button(chosen)

    def _make_home_page(self):
        container = QWidget()
        layout = QVBoxLayout(container)
        layout.setContentsMargins(40, 30, 40, 30)
        layout.setSpacing(20)
        layout.setAlignment(Qt.AlignmentFlag.AlignTop)

        title_row = QHBoxLayout()
        title_row.setSpacing(12)
        title = TitleLabel("红米 G Pro 27U Toolbox", container)
        title_font = title.font()
        title_font.setPixelSize(28)
        title_font.setBold(True)
        title.setFont(title_font)
        title_row.addWidget(title, 0, Qt.AlignmentFlag.AlignVCenter)

        self.btn_home_update = PrimaryPushButton(FIF.UPDATE, "发现新版本", container)
        self.btn_home_update.setVisible(False)
        self.btn_home_update.clicked.connect(lambda: self.open_available_update_release())
        title_row.addWidget(self.btn_home_update, 0, Qt.AlignmentFlag.AlignVCenter)
        title_row.addStretch(1)
        layout.addLayout(title_row)

        subtitle = BodyLabel("通过无线 ADB 连接并调优您的 MiniLED 旗舰显示器", container)
        sub_font = subtitle.font()
        sub_font.setPixelSize(14)
        subtitle.setFont(sub_font)
        layout.addWidget(subtitle)

        # Connection Card
        conn_card = SimpleCardWidget(container)
        conn_layout = QVBoxLayout(conn_card)
        conn_layout.setContentsMargins(20, 20, 20, 20)
        conn_layout.setSpacing(15)

        conn_title = SubtitleLabel("连接到显示器", conn_card)
        conn_layout.addWidget(conn_title)

        # IP Row
        row1 = QHBoxLayout()
        row1.setSpacing(10)
        
        ip_label = BodyLabel("显示器 IP:", conn_card)
        row1.addWidget(ip_label)
        
        self.ip_entry = LineEdit(conn_card)
        self.ip_entry.setPlaceholderText("请输入 IP 地址")
        settings = load_settings()
        saved_ip = settings.get("saved_ip", "")
        self.ip_entry.setText(saved_ip)
        self.ip_entry.setFixedWidth(250)
        row1.addWidget(self.ip_entry)

        self.connect_btn = PrimaryPushButton(FIF.WIFI, "开始连接", conn_card)
        self.connect_btn.clicked.connect(self.connect)
        row1.addWidget(self.connect_btn)

        self.scan_btn = PushButton(FIF.SEARCH, "扫描内网", conn_card)
        self.scan_btn.clicked.connect(self.scan_net)
        row1.addWidget(self.scan_btn)

        self.disconnect_btn = PushButton(FIF.CLOSE, "断开连接", conn_card)
        self.disconnect_btn.clicked.connect(self.disconnect_adb)
        row1.addWidget(self.disconnect_btn)

        self.scan_settings_btn = PushButton(FIF.SETTING, "扫描设置", conn_card)
        self.scan_settings_btn.setToolTip(
            "点名哪些网卡/网段始终参与扫描。创建 Hyper-V 外部虚拟交换机后，IP 会跑到 "
            "vEthernet 上，程序会自动回退用它；这里是给自动没覆盖到的情况兜底。")
        self.scan_settings_btn.clicked.connect(self._open_scan_settings)
        row1.addWidget(self.scan_settings_btn)
        row1.addStretch(1)
        conn_layout.addLayout(row1)

        # Dropdown and Status
        row2 = QHBoxLayout()
        row2.setSpacing(10)

        dev_label = BodyLabel("已扫描设备:", conn_card)
        row2.addWidget(dev_label)

        self.dev_combo = ComboBox(conn_card)
        self.dev_combo.setPlaceholderText("请选择扫描到的显示器...")
        self.dev_combo.setFixedWidth(250)
        self.dev_combo.currentIndexChanged.connect(self._on_dev_sel)
        row2.addWidget(self.dev_combo)

        status_prefix = BodyLabel("连接状态:", conn_card)
        row2.addWidget(status_prefix)

        self.status_label = BodyLabel("未连接", conn_card)
        self.status_label.setStyleSheet("color: #d83b01; font-weight: bold; font-size: 14px;")
        row2.addWidget(self.status_label)

        self.conn_mode_btn = PushButton(
            f"连接模式: {format_connection_mode_label(settings.get('connection_mode'))}",
            conn_card,
        )
        self.conn_mode_btn.setToolTip("切换兼容模式 (ADB) 与混合加速 (Daemon)")
        self.conn_mode_btn.clicked.connect(self._open_connection_mode_dialog)
        row2.addWidget(self.conn_mode_btn)

        row2.addStretch(1)
        conn_layout.addLayout(row2)

        layout.addWidget(conn_card)

        # Log Card
        log_card = SimpleCardWidget(container)
        log_card.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        log_layout = QVBoxLayout(log_card)
        log_layout.setContentsMargins(15, 15, 15, 15)
        log_layout.setSpacing(12)
        
        log_title = SubtitleLabel("实时操作日志", log_card)
        log_layout.addWidget(log_title)

        self.log_widget = QPlainTextEdit(log_card)
        self.log_widget.setReadOnly(True)
        self.log_widget.setStyleSheet("""
            QPlainTextEdit {
                background-color: #1e1e1e;
                color: #00ff00;
                font-family: 'Consolas', 'Courier New', monospace;
                font-size: 12px;
                border: 1px solid rgba(255, 255, 255, 0.1);
                border-radius: 4px;
            }
        """)
        self.log_widget.setFixedHeight(220)
        self.log_widget.document().setMaximumBlockCount(500)
        self.log_widget.appendPlainText("[00:00:00] 系统就绪，等待连接...")
        log_layout.addWidget(self.log_widget)

        log_btn_row = QHBoxLayout()
        self.log_file_toggle = CheckBox("记录到本地文件", log_card)
        self.log_file_toggle.setChecked(False)
        self.log_file_toggle.stateChanged.connect(self._toggle_log_file)
        log_btn_row.addWidget(self.log_file_toggle)
        self.verbose_log_toggle = CheckBox("详细日志", log_card)
        self.verbose_log_toggle.setChecked(bool(load_settings().get("verbose_log", False)))
        self.verbose_log_toggle.setToolTip(
            "显示页面回读与预设逐项跳过明细（开启「记录到本地文件」时文件内始终保留完整明细）"
        )
        self.verbose_log_toggle.stateChanged.connect(self._toggle_verbose_log)
        log_btn_row.addSpacing(12)
        log_btn_row.addWidget(self.verbose_log_toggle)
        log_btn_row.addStretch(1)
        export_log_btn = PushButton(FIF.SHARE, "导出日志", log_card)
        export_log_btn.clicked.connect(self._export_log)
        log_btn_row.addWidget(export_log_btn)
        open_log_btn = PushButton(FIF.FOLDER, "打开日志目录", log_card)
        open_log_btn.clicked.connect(self._open_log_dir)
        log_btn_row.addWidget(open_log_btn)
        log_layout.addLayout(log_btn_row)

        layout.addWidget(log_card, 0, Qt.AlignmentFlag.AlignTop)
        layout.addStretch(1)
        return container

    def _make_picture_page(self):
        scroll = ScrollArea(self)
        scroll.setWidgetResizable(True)
        scroll.setStyleSheet("QScrollArea { border: none; background: transparent; }")

        container = QWidget()
        container.setObjectName("Container")
        container.setStyleSheet("#Container { background: transparent; }")
        layout = QVBoxLayout(container)
        layout.setContentsMargins(30, 20, 30, 20)
        layout.setSpacing(15)
        layout.setAlignment(Qt.AlignmentFlag.AlignTop)



        title_row = QHBoxLayout()
        title = SubtitleLabel("画面设置", container)

        title_row.addWidget(title)
        title_row.addStretch(1)
        refresh_pic_btn = PushButton(FIF.UPDATE, "刷新数据", container)
        refresh_pic_btn.clicked.connect(lambda: self._force_refresh_page("picturePage"))
        title_row.addWidget(refresh_pic_btn)
        layout.addLayout(title_row)


        # Mode Selector Card
        lf = SimpleCardWidget(container)
        lf_layout = QVBoxLayout(lf)
        lf_layout.setContentsMargins(15, 15, 15, 15)
        lf_layout.addWidget(BodyLabel("画面模式", lf))
        
        h = QHBoxLayout()
        h.setSpacing(10)
        h.setAlignment(Qt.AlignmentFlag.AlignLeft)
        for val, name in [(14, "标准"), (10, "游戏"), (9, "电影")]:
            b = ToggleButton(name, lf)
            b.setCheckable(True)
            b.setFixedWidth(100)
            b.clicked.connect(lambda checked=False, v=val, n=name: self._set_mode(v, n))
            h.addWidget(b)
            self.mode_btns[val] = b
        h.addSpacing(20)
        reset_mode_btn = PushButton("恢复默认", lf)
        reset_mode_btn.setFixedWidth(100)
        reset_mode_btn.clicked.connect(self._reset_current_mode)
        h.addWidget(reset_mode_btn)
        self.picture_mode_hint_label = BodyLabel("当前场景：未刷新", lf)

        h.addWidget(self.picture_mode_hint_label)
        h.addStretch(1)
        # 自动调整亮度（光感）：开关控件放这一行，状态由 MTK 侧读数同步
        h.addWidget(BodyLabel("自动调整亮度", lf))
        self.light_sensor_switch = SwitchButton(lf)
        self.light_sensor_switch.setOnText("开")
        self.light_sensor_switch.setOffText("关")
        self.light_sensor_switch.checkedChanged.connect(self._set_light_sensor)
        h.addWidget(self.light_sensor_switch)
        lf_layout.addLayout(h)

        # Windows HDR 切换时跟随当前模式组（标准 14↔18 / 游戏 10↔16 / 电影 9↔17）
        lf_layout.addSpacing(4)
        hdr_follow_sep = QFrame(lf)
        hdr_follow_sep.setFixedHeight(1)
        hdr_follow_sep.setStyleSheet(
            "background-color: rgba(127, 127, 127, 60); border: none;"
        )
        lf_layout.addWidget(hdr_follow_sep)
        lf_layout.addSpacing(4)

        hdr_follow_row = QHBoxLayout()
        hdr_follow_row.setSpacing(12)
        hdr_follow_text = QVBoxLayout()
        hdr_follow_text.setSpacing(2)
        self.hdr_picture_mode_follow_title_label = BodyLabel("HDR 切换时保持当前画面模式", lf)
        hdr_follow_desc = CaptionLabel(
            "开关 HDR 时自动保持对应的画面模式（标准、游戏、电影），避免显示器跳回上次使用的 HDR 模式。",
            lf,
        )
        hdr_follow_desc.setTextColor(QColor(120, 120, 120), QColor(255, 255, 255, 140))
        hdr_follow_desc.setWordWrap(True)
        hdr_follow_text.addWidget(self.hdr_picture_mode_follow_title_label)
        hdr_follow_text.addWidget(hdr_follow_desc)

        self.chk_hdr_picture_mode_follow = SwitchButton(lf)
        self.chk_hdr_picture_mode_follow.setOnText("开")
        self.chk_hdr_picture_mode_follow.setOffText("关")
        self.chk_hdr_picture_mode_follow.setChecked(
            bool(load_settings().get("hdr_picture_mode_follow_enabled", False))
        )
        self.chk_hdr_picture_mode_follow.checkedChanged.connect(
            lambda checked: self._toggle_hdr_picture_mode_follow(checked)
        )
        hdr_follow_row.addLayout(hdr_follow_text, 1)
        hdr_follow_row.addWidget(
            self.chk_hdr_picture_mode_follow, 0, Qt.AlignmentFlag.AlignVCenter
        )
        lf_layout.addLayout(hdr_follow_row)

        layout.addWidget(lf)

        # Sliders（背光硬件不可置 0，最小仍为 1，视觉刻度按 0..100 绘制以保证 50 等刻度与下方滑条对齐）
        self._add_slider(layout, "背光", "backlight", 1, 100, 50, jni_key="g_disp__disp_back_light", settings_keys=["picture_backlight", "xiaomi_picture_backlight"], visual_lo=0)
        self._add_slider(layout, "黑色级别", "black_level", 0, 100, 50, settings_keys=["picture_brightness"])
        self._add_slider(layout, "对比度", "contrast", 0, 100, 50, settings_keys=["picture_contrast"])
        self._add_slider(layout, "饱和度", "saturation", 0, 100, 50, settings_keys=["picture_saturation"])
        self._add_slider(layout, "色调", "hue", 0, 100, 50, settings_keys=["picture_hue"])
        self._add_slider(layout, "锐度", "sharpness", 0, 100, 1, settings_keys=["picture_sharpness"])

        # Button Groups
        self._btn_section(layout, "色温", [
            ("冷色", 0, lambda _: self._set_color_temp(1, 0, "色温: 冷色")),
            ("标准", 1, lambda _: self._set_color_temp(2, 1, "色温: 标准")),
            ("暖色", 2, lambda _: self._set_color_temp(3, 2, "色温: 暖色")),
            ("原色", 8, lambda _: self._set_color_temp(6, 8, "色温: 原色")),
            ("自定义", 3, lambda _: self._set_color_temp(0, 3, "色温: 自定义")),
        ], state_key="picture_color_temperature")
        self._add_color_gain_slider(layout, "红色增益", "red_gain", "picture_red_gain", "g_video__clr_gain_r")
        self._add_color_gain_slider(layout, "绿色增益", "green_gain", "picture_green_gain", "g_video__clr_gain_g")
        self._add_color_gain_slider(layout, "蓝色增益", "blue_gain", "picture_blue_gain", "g_video__clr_gain_b")

        # 自动控光设置：开关/状态来源/jar 状态与保存配置收在弹出窗里，
        # 入口按钮固定在精密控光这一行的最右边，点击弹出、点关闭关掉。
        _ld_settings = load_settings()
        self.ld_auto_settings_btn = PushButton("自动控光设置", container)
        self.ld_auto_settings_btn.clicked.connect(self._show_ld_auto_panel)

        self.ld_auto_dialog = LdAutoSettingsDialog(self)
        _ld_panel_layout = self.ld_auto_dialog.body_layout

        # 只有一套 HDR/SDR 记忆：下面那个开关决定由电脑端轮询执行，
        # 还是托管到显示器端由 jar 按信号执行，两边的值保持同步。
        def _ld_switch_row(title, desc):
            # 与预设选项弹窗一致的行式：左边标题+说明，右边开关。
            row = QHBoxLayout()
            row.setSpacing(12)
            text_col = QVBoxLayout()
            text_col.setSpacing(2)
            title_lbl = BodyLabel(title, self.ld_auto_dialog)
            desc_lbl = CaptionLabel(desc, self.ld_auto_dialog)
            desc_lbl.setWordWrap(True)
            text_col.addWidget(title_lbl)
            text_col.addWidget(desc_lbl)
            switch = SwitchButton(self.ld_auto_dialog)
            switch.setOnText("开")
            switch.setOffText("关")
            row.addLayout(text_col, 1)
            row.addWidget(switch, 0, Qt.AlignmentFlag.AlignVCenter)
            return row, title_lbl, switch

        _ld_row, self.ld_memory_title_label, self.chk_hdr_local_dimming_memory = _ld_switch_row(
            "HDR/SDR 分区控光记忆",
            "按 HDR/SDR 分别记住一套精密控光档位，切换时自动套用。",
        )
        self.chk_hdr_local_dimming_memory.setChecked(_ld_settings.get("hdr_sdr_local_dimming_enabled", False))
        self.chk_hdr_local_dimming_memory.checkedChanged.connect(self._toggle_hdr_local_dimming_memory)
        _ld_panel_layout.addLayout(_ld_row)

        _ld_row, self.ld_device_title_label, self.chk_hdr_ld_on_device = _ld_switch_row(
            "托管到显示器端（支持其他信源 & 关软件生效）",
            "开启时把当前 SDR/HDR 两套值同步到显示器，之后由 jar 按信号自动套用，"
            "两者学习的档位都会同步回来；重启/深待机后需重新打开软件拉起。",
        )
        self.chk_hdr_ld_on_device.setChecked(_ld_settings.get("hdr_local_dimming_memory_on_device", False))
        self.chk_hdr_ld_on_device.checkedChanged.connect(self._toggle_hdr_ld_on_device)
        _ld_panel_layout.addLayout(_ld_row)

        _ld_target_row = QHBoxLayout()
        _ld_target_row.setSpacing(15)
        _ld_target_row.addWidget(BodyLabel("HDR 状态来源", self.ld_auto_dialog))
        self.hdr_target_combo = RefreshableComboBox(self.ld_auto_dialog)
        self.hdr_target_combo.setToolTip(
            "未选定时按 EDID 厂商码（XMI）自动识别小米系显示器；"
            "识别不到或识别错的请手动指定。电脑端模式才读这里的状态；"
            "显示器端模式按输入信号判断，不用这里。")
        self._hdr_target_display_ids = [""]
        self._reload_hdr_target_displays()
        self.hdr_target_combo.setBeforePopup(self._reload_hdr_target_displays)
        self.hdr_target_combo.currentIndexChanged.connect(self._select_hdr_target_display)
        _ld_target_row.addWidget(self.hdr_target_combo)
        _ld_target_row.addStretch()
        _ld_panel_layout.addLayout(_ld_target_row)

        self.hdr_memory_status_label = CaptionLabel("当前信号：未检测", self.ld_auto_dialog)
        self.hdr_memory_status_label.setTextColor(QColor(120, 120, 120), QColor(255, 255, 255, 140))
        self.hdr_memory_status_label.setWordWrap(True)
        _ld_panel_layout.addWidget(self.hdr_memory_status_label)

        self.ld_jar_status_label = CaptionLabel("jar 状态：未检测", self.ld_auto_dialog)
        self.ld_jar_status_label.setTextColor(QColor(120, 120, 120), QColor(255, 255, 255, 140))
        self.ld_jar_status_label.setWordWrap(True)
        _ld_panel_layout.addWidget(self.ld_jar_status_label)

        self._btn_section(layout, "精密控光", [
            ("关", 0, lambda _: self._jni("g_video__vid_local_dimming", 0, "picture_local_dimming", "精密控光: 关", "tv_picture_video_local_dimming")),
            ("低", 1, lambda _: self._jni("g_video__vid_local_dimming", 1, "picture_local_dimming", "精密控光: 低", "tv_picture_video_local_dimming")),
            ("中", 2, lambda _: self._jni("g_video__vid_local_dimming", 2, "picture_local_dimming", "精密控光: 中", "tv_picture_video_local_dimming")),
            ("高", 3, lambda _: self._jni("g_video__vid_local_dimming", 3, "picture_local_dimming", "精密控光: 高", "tv_picture_video_local_dimming")),
        ], state_key="picture_local_dimming", right_widget=self.ld_auto_settings_btn)

        self.hdr_tone_mapping_card = self._btn_section(layout, "HDR 色调映射", [
            ("HGiG", 0, lambda _: self._set_hdr_tone_mapping(0, "HGiG")),
            ("层次", 1, lambda _: self._set_hdr_tone_mapping(1, "层次")),
            ("动态", 2, lambda _: self._set_hdr_tone_mapping(2, "动态")),
            ("明亮", 3, lambda _: self._set_hdr_tone_mapping(3, "明亮")),
        ], state_key="settings_display_hdr_color_tone")
        self._update_hdr_tone_mapping_visibility()

        self._btn_section(layout, "动态清晰度", [
            ("关", 0, lambda _: self._jni("g_video__vid_insert_black", 0, "picture_dynamic_definition", "动态清晰度: 关")),
            ("低", 1, lambda _: self._jni("g_video__vid_insert_black", 1, "picture_dynamic_definition", "动态清晰度: 低")),
            ("中", 2, lambda _: self._jni("g_video__vid_insert_black", 2, "picture_dynamic_definition", "动态清晰度: 中")),
            ("高", 3, lambda _: self._jni("g_video__vid_insert_black", 3, "picture_dynamic_definition", "动态清晰度: 高")),
        ], state_key="picture_dynamic_definition")

        self._btn_section(layout, "灰阶响应时间", [
            ("普通", 1, lambda _: self._jni("g_video__vid_od_response_time", 1, "picture_response_time", "响应时间: 普通")),
            ("快速", 2, lambda _: self._jni("g_video__vid_od_response_time", 2, "picture_response_time", "响应时间: 快速")),
            ("高速", 3, lambda _: self._jni("g_video__vid_od_response_time", 3, "picture_response_time", "响应时间: 高速")),
        ], state_key="picture_response_time")

        self._btn_section(layout, "色域", [
            ("自动", 0, lambda _: self._jni("g_video__vid_gamut_mapping_mode", 0, "tv_picture_advanced_video_color_space", "色域: 自动", "tv_picture_video_color_space")),
            ("sRGB", 3, lambda _: self._jni("g_video__vid_gamut_mapping_mode", 3, "tv_picture_advanced_video_color_space", "色域: sRGB", "tv_picture_video_color_space")),
            ("DCI-P3", 6, lambda _: self._jni("g_video__vid_gamut_mapping_mode", 6, "tv_picture_advanced_video_color_space", "色域: DCI-P3", "tv_picture_video_color_space")),
            ("AdobeRGB", 4, lambda _: self._jni("g_video__vid_gamut_mapping_mode", 4, "tv_picture_advanced_video_color_space", "色域: Adobe RGB", "tv_picture_video_color_space")),
            ("BT2020", 5, lambda _: self._jni("g_video__vid_gamut_mapping_mode", 5, "tv_picture_advanced_video_color_space", "色域: BT2020", "tv_picture_video_color_space")),
            ("BT709", 7, lambda _: self._jni("g_video__vid_gamut_mapping_mode", 7, "tv_picture_advanced_video_color_space", "色域: BT709", "tv_picture_video_color_space")),
        ], state_key="tv_picture_advanced_video_color_space")

        self._btn_section(
            layout,
            "运动补偿",
            [
                (label, val, lambda _, v=val, n=label: self._set_memc(v, n))
                for val, label in MEMC_OPTIONS
            ],
            state_key=MEMC_SETTINGS_KEY,
            hint="仅支持电影/游戏等非标准模式；需关闭 FreeSync、320Hz/DLG 且输入信号 ≤ 120Hz 时生效",
        )

        scroll.setWidget(container)
        return scroll

    def _make_game_page(self):
        scroll = ScrollArea(self)
        scroll.setWidgetResizable(True)
        scroll.setStyleSheet("QScrollArea { border: none; background: transparent; }")

        container = QWidget()
        container.setObjectName("Container")
        container.setStyleSheet("#Container { background: transparent; }")
        layout = QVBoxLayout(container)
        layout.setContentsMargins(30, 20, 30, 20)
        layout.setSpacing(15)
        layout.setAlignment(Qt.AlignmentFlag.AlignTop)



        title_row = QHBoxLayout()
        title = SubtitleLabel("游戏模式", container)

        title_row.addWidget(title)
        title_row.addStretch(1)
        refresh_game_btn = PushButton(FIF.UPDATE, "刷新数据", container)
        refresh_game_btn.clicked.connect(lambda: self._force_refresh_page("gamePage"))
        title_row.addWidget(refresh_game_btn)
        layout.addLayout(title_row)

        self.game_mode_hint_label = BodyLabel("当前画面模式未知；高亮值尚未确认是否生效。", container)
        self.game_mode_hint_label.setStyleSheet(warning_hint_style())
        layout.addWidget(self.game_mode_hint_label)

        # Game Switches
        self._btn_section(layout, "准星", [("关", 0, lambda _: self._fs(0))]+[(str(i), i, lambda _, v=i: self._fs(v)) for i in range(1,6)], state_key="front_sight_index")
        
        self._btn_section(layout, "动态准星", [
            ("关", 0, lambda _: self._set_game_feature("mt_game_dynamic_ft", 0, "动态准星: 关")),
            ("开", 1, lambda _: self._set_game_feature("mt_game_dynamic_ft", 1, "动态准星: 开")),
        ], state_key="mt_game_dynamic_ft")

        self._btn_section(layout, "狙击镜", [
            ("关", 0, lambda _: self._set_game_feature("mt_game_scope", 0, "狙击镜: 关")),
            ("1.1x", 1, lambda _: self._set_game_feature("mt_game_scope", 1, "狙击镜: 1.1x")),
            ("1.3x", 3, lambda _: self._set_game_feature("mt_game_scope", 3, "狙击镜: 1.3x")),
            ("1.5x", 5, lambda _: self._set_game_feature("mt_game_scope", 5, "狙击镜: 1.5x")),
            ("1.7x", 7, lambda _: self._set_game_feature("mt_game_scope", 7, "狙击镜: 1.7x")),
            ("2.0x", 10, lambda _: self._set_game_feature("mt_game_scope", 10, "狙击镜: 2.0x")),
        ], state_key="mt_game_scope")

        self._btn_section(layout, "狙击镜夜视", [
            ("关", 0, lambda _: self._set_game_feature("mt_game_scope_night", 0, "狙击镜夜视: 关")),
            ("开", 1, lambda _: self._set_game_feature("mt_game_scope_night", 1, "狙击镜夜视: 开")),
        ], state_key="mt_game_scope_night")

        self._btn_section(layout, "320Hz竞技模式", [
            ("关", 0, lambda _: self._320(False)),
            ("开", 1, lambda _: self._320(True)),
        ], state_key="mode_320")

        self._btn_section(layout, "FreeSync Premium Pro", [
            ("关", 0, lambda _: self._fsync(False)),
            ("开", 1, lambda _: self._fsync(True)),
        ], state_key="freesync")

        self._btn_section(layout, "FPS计数器", [
            ("关", 0, lambda _: self._set("monitor_menu_fps_counter", 0, "FPS: 关")),
            ("刷新率", 1, lambda _: self._set("monitor_menu_fps_counter", 1, "FPS: 刷新率")),
            ("柱状图", 2, lambda _: self._set("monitor_menu_fps_counter", 2, "FPS: 柱状图")),
        ], state_key="monitor_menu_fps_counter")

        self._btn_section(layout, "秒表", [
            ("关", 0, lambda _: self._set("monitor_menu_stopwatch", 0, "秒表: 关")),
            ("开", 1, lambda _: self._set("monitor_menu_stopwatch", 1, "秒表: 开")),
        ], state_key="monitor_menu_stopwatch")

        self._btn_section(layout, "定时器", [
            ("关", 0, lambda _: self._set("monitor_menu_timer", 0, "定时器: 关")),
            ("1分钟", 60, lambda _: self._set("monitor_menu_timer", 60, "定时器: 1分钟")),
            ("5分钟", 300, lambda _: self._set("monitor_menu_timer", 300, "定时器: 5分钟")),
            ("30分钟", 1800, lambda _: self._set("monitor_menu_timer", 1800, "定时器: 30分钟")),
            ("60分钟", 3600, lambda _: self._set("monitor_menu_timer", 3600, "定时器: 60分钟")),
        ], state_key="monitor_menu_timer")

        scroll.setWidget(container)
        return scroll

    def _make_source_page(self):
        scroll = ScrollArea(self)
        scroll.setWidgetResizable(True)
        scroll.setStyleSheet("QScrollArea { border: none; background: transparent; }")

        container = QWidget()
        container.setObjectName("Container")
        container.setStyleSheet("#Container { background: transparent; }")
        layout = QVBoxLayout(container)
        layout.setContentsMargins(40, 30, 40, 30)
        layout.setSpacing(20)
        layout.setAlignment(Qt.AlignmentFlag.AlignTop)

        title_row = QHBoxLayout()
        title = SubtitleLabel("信号源与音频", container)

        title_row.addWidget(title)
        title_row.addStretch(1)
        refresh_source_btn = PushButton(FIF.UPDATE, "刷新数据", container)
        refresh_source_btn.clicked.connect(lambda: self._force_refresh_page("sourcePage"))
        title_row.addWidget(refresh_source_btn)
        layout.addLayout(title_row)

        card = SimpleCardWidget(container)
        card_layout = QVBoxLayout(card)
        card_layout.setContentsMargins(20, 20, 20, 20)
        card_layout.setSpacing(15)

        source_card_title = BodyLabel("输入信号源", card)
        source_card_title.setAlignment(Qt.AlignmentFlag.AlignCenter)
        card_layout.addWidget(source_card_title)

        btn_layout = QHBoxLayout()
        btn_layout.setSpacing(12)
        btn_layout.setAlignment(Qt.AlignmentFlag.AlignCenter)

        if "mitv.tvplayer.hdmi.last.source" not in self.state_buttons:
            self.state_buttons["mitv.tvplayer.hdmi.last.source"] = {}

        for v, n in [(23, "HDMI 1"), (24, "HDMI 2"), (29, "DP"), (30, "USBC")]:
            b = ToggleButton(n, card)
            b.setCheckable(True)
            b.setFixedSize(120, 45)
            b.clicked.connect(lambda checked=False, val=v, name=n: self._on_source_button_clicked(val, name))
            btn_layout.addWidget(b)
            self.state_buttons["mitv.tvplayer.hdmi.last.source"][v] = b

        card_layout.addLayout(btn_layout)
        layout.addWidget(card)

        # Active Source Status Card
        status_card = SimpleCardWidget(container)
        status_layout = QVBoxLayout(status_card)
        status_layout.setContentsMargins(20, 20, 20, 20)
        status_layout.setAlignment(Qt.AlignmentFlag.AlignCenter)

        lbl = BodyLabel("当前活跃信号源", status_card)

        lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        status_layout.addWidget(lbl)

        self.source_label = TitleLabel("未知", status_card)
        self.source_label.setStyleSheet("color: #00bcd4; font-size: 32px; font-weight: bold; margin-top: 10px;")
        self.source_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        status_layout.addWidget(self.source_label)

        layout.addWidget(status_card)

        # Sound Output Card
        sound_card = SimpleCardWidget(container)
        sound_layout = QVBoxLayout(sound_card)
        sound_layout.setContentsMargins(20, 20, 20, 20)
        sound_layout.setSpacing(15)

        sound_card_title = BodyLabel("声音输出", sound_card)
        sound_card_title.setAlignment(Qt.AlignmentFlag.AlignCenter)
        sound_layout.addWidget(sound_card_title)

        sound_btn_layout = QHBoxLayout()
        sound_btn_layout.setSpacing(12)
        sound_btn_layout.setAlignment(Qt.AlignmentFlag.AlignCenter)

        if SOUND_OUTPUT_SETTINGS_KEY not in self.state_buttons:
            self.state_buttons[SOUND_OUTPUT_SETTINGS_KEY] = {}

        for v, n in SOUND_OUTPUT_OPTIONS:
            b = ToggleButton(n, sound_card)
            b.setCheckable(True)
            b.setFixedSize(168, 45)
            b.clicked.connect(lambda checked=False, val=v, name=n: self._on_sound_output_clicked(val, name))
            sound_btn_layout.addWidget(b)
            self.state_buttons[SOUND_OUTPUT_SETTINGS_KEY][v] = b

        sound_layout.addLayout(sound_btn_layout)
        layout.addWidget(sound_card)

        # Active Sound Output Status Card
        sound_status_card = SimpleCardWidget(container)
        sound_status_layout = QVBoxLayout(sound_status_card)
        sound_status_layout.setContentsMargins(20, 20, 20, 20)
        sound_status_layout.setAlignment(Qt.AlignmentFlag.AlignCenter)

        sound_lbl = BodyLabel("当前声音输出", sound_status_card)
        sound_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        sound_status_layout.addWidget(sound_lbl)

        self.sound_output_label = TitleLabel("未知", sound_status_card)
        self.sound_output_label.setStyleSheet("color: #00bcd4; font-size: 32px; font-weight: bold; margin-top: 10px;")
        self.sound_output_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        sound_status_layout.addWidget(self.sound_output_label)

        layout.addWidget(sound_status_card)

        # Monitor Volume Card
        volume_card = SimpleCardWidget(container)
        volume_layout = QHBoxLayout(volume_card)
        volume_layout.setContentsMargins(20, 14, 20, 14)
        volume_layout.setSpacing(12)

        volume_title = BodyLabel("显示器音量", volume_card)
        volume_title.setFixedWidth(100)
        volume_layout.addWidget(volume_title)

        volume_slider = PageScrollSlider(Qt.Orientation.Horizontal, volume_card)
        volume_slider.setRange(0, 100)
        volume_slider.setValue(15)
        volume_layout.addWidget(volume_slider)

        volume_val_label = BodyLabel("15", volume_card)
        volume_val_label.setFixedWidth(40)
        volume_val_label.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        volume_layout.addWidget(volume_val_label)

        self.sound_mute_btn = ToggleButton("静音", volume_card)
        self.sound_mute_btn.setCheckable(True)
        self.sound_mute_btn.setFixedSize(84, 34)
        self.sound_mute_btn.clicked.connect(self._on_sound_mute_clicked)
        volume_layout.addWidget(self.sound_mute_btn)

        volume_slider.valueChanged.connect(lambda v: volume_val_label.setText(str(v)))
        self.sliders["volume_music_speaker"] = (volume_slider, volume_val_label)

        volume_debounce = QTimer(volume_card)
        volume_debounce.setSingleShot(True)
        volume_debounce.setInterval(300)
        volume_debounce.timeout.connect(lambda: self.set_media_volume(volume_slider.value()))
        volume_slider.valueChanged.connect(lambda _v: volume_debounce.start())
        self._register_slider_debounce_timer("volume_music_speaker", volume_debounce)

        layout.addWidget(volume_card)

        sync_conn = getattr(self, "_sync_source_page_connection_state", None)
        if callable(sync_conn):
            sync_conn()

        scroll.setWidget(container)
        return scroll

    def _on_source_button_clicked(self, val, name):
        self._set("mitv.tvplayer.hdmi.last.source", val, name)
        if not getattr(self, "adb_connected", False) and hasattr(self, "_optimistic_highlight"):
            current = getattr(self, "current_vals", {}).get("mitv.tvplayer.hdmi.last.source")
            self._optimistic_highlight("mitv.tvplayer.hdmi.last.source", current)

    def _on_sound_output_clicked(self, val, name):
        self.set_sound_output(val, name)
        if not getattr(self, "adb_connected", False) and hasattr(self, "_optimistic_highlight"):
            current = getattr(self, "current_vals", {}).get(SOUND_OUTPUT_SETTINGS_KEY)
            self._optimistic_highlight(SOUND_OUTPUT_SETTINGS_KEY, current)

    def _on_sound_mute_clicked(self, checked=False):
        self.toggle_media_mute(muted=bool(checked))
        if not getattr(self, "adb_connected", False) and hasattr(self, "_highlight_btn"):
            current = bool(getattr(self, "current_vals", {}).get("media_muted", 0))
            self._highlight_btn(self.sound_mute_btn, current)

    def _make_light_page(self):
        scroll = ScrollArea(self)
        scroll.setWidgetResizable(True)
        scroll.setStyleSheet("QScrollArea { border: none; background: transparent; }")

        container = QWidget()
        container.setObjectName("Container")
        container.setStyleSheet("#Container { background: transparent; }")
        layout = QVBoxLayout(container)
        layout.setContentsMargins(30, 20, 30, 20)
        layout.setSpacing(15)
        layout.setAlignment(Qt.AlignmentFlag.AlignTop)

        title_row = QHBoxLayout()
        title = SubtitleLabel("屏幕灯", container)

        title_row.addWidget(title)
        title_row.addStretch(1)
        refresh_light_btn = PushButton(FIF.UPDATE, "刷新数据", container)
        refresh_light_btn.clicked.connect(lambda: self._force_refresh_page("lightPage"))
        title_row.addWidget(refresh_light_btn)
        layout.addLayout(title_row)

        self._btn_section(layout, "炫彩灯模式", [
            ("关闭", 4, lambda _: self._set_screen_light_mode(4, "关闭")),
            ("照明", 0, lambda _: self._set_screen_light_mode(0, "照明")),
            ("纯色", 2, lambda _: self._set_screen_light_mode(2, "纯色")),
            ("屏幕同色", 1, lambda _: self._set_screen_light_mode(1, "屏幕同色")),
            ("七彩梦境（循环）", 3, lambda _: self._set_screen_light_mode(3, "七彩梦境（循环）")),
        ], state_key="atmosphere_light_switcher_pm2")

        self._add_light_slider(layout, "亮度挡位", "atmosphere_illumination", 1, 15, 10)

        self._btn_section(layout, "照明色温", [
            ("2700K", 0, lambda _: self._set_screen_light_color_temp(0, "2700K")),
            ("4000K", 1, lambda _: self._set_screen_light_color_temp(1, "4000K")),
            ("6500K", 2, lambda _: self._set_screen_light_color_temp(2, "6500K")),
        ], state_key="atmosphere_light_color_temp")

        self._btn_section(layout, "纯色颜色", [
            ("冰蓝", 0, lambda _: self._set_screen_light_color_value(0, "冰蓝")),
            ("流金", 1, lambda _: self._set_screen_light_color_value(1, "流金")),
            ("天青", 2, lambda _: self._set_screen_light_color_value(2, "天青")),
            ("草地", 3, lambda _: self._set_screen_light_color_value(3, "草地")),
            ("日落", 4, lambda _: self._set_screen_light_color_value(4, "日落")),
        ], state_key="atmosphere_light_color_value")

        scroll.setWidget(container)
        return scroll

    # ── 托盘快捷菜单自定义 ────────────────────────────────────────

    # ── 托盘快捷菜单自定义 ────────────────────────────────────────
    # 「已加入」用纯 item + TrayRowDelegate（行内 ▲▼✕ 由委托绘制），
    # 「可添加」只在构建时建一次，之后仅同步开关状态。

    def _tray_add_item(self, entry_id):
        ids = self._tray_item_ids()
        if entry_id not in ids:
            ids.append(entry_id)
            update_settings({"tray_items": ids})
        self._tray_sync_both()

    def _tray_remove_item(self, entry_id):
        ids = [i for i in self._tray_item_ids() if i != entry_id]
        update_settings({"tray_items": ids})
        self._tray_sync_both()

    def _tray_move_item(self, entry_id, delta):
        ids = self._tray_item_ids()
        if entry_id not in ids:
            return
        index = ids.index(entry_id)
        target = max(0, min(len(ids) - 1, index + delta))
        if target == index:
            return
        ids.insert(target, ids.pop(index))
        update_settings({"tray_items": ids})
        # 顺序变了只需刷新左侧列表，右侧开关状态不变
        self._tray_sync_enabled()

    def _tray_sync_both(self):
        self._tray_sync_enabled()
        self._tray_sync_switches()

    def _tray_ordered_ids(self):
        entries = {e["id"]: e for e in self.tray_entry_catalog()}
        return [i for i in self._tray_item_ids() if i in entries]

    def _tray_sync_enabled(self):
        """重建「已加入」列表的 items（纯 item，开销极小）。"""
        widget = getattr(self, "tray_enabled_list", None)
        if widget is None:
            return
        entries = {e["id"]: e for e in self.tray_entry_catalog()}
        ids = self._tray_ordered_ids()

        previous = getattr(self, "_tray_suppress_reorder", False)
        self._tray_suppress_reorder = True
        try:
            widget.clear()
            for entry_id in ids:
                item = QListWidgetItem(entries[entry_id]["label"], widget)
                item.setSizeHint(QSize(0, TRAY_ROW_HEIGHT))
                item.setData(Qt.ItemDataRole.UserRole, entry_id)
                widget.addItem(item)
        finally:
            self._tray_suppress_reorder = previous

        self._tray_apply_list_height()
        if getattr(self, "tray_empty_hint", None) is not None:
            self.tray_empty_hint.setVisible(not ids)
        if getattr(self, "tray_enabled_title", None) is not None:
            self.tray_enabled_title.setText(f"已加入（{len(ids)}）")

    def _tray_apply_list_height(self):
        """高度按实际行高求和；超过上限则封顶并启用内部滚动条。"""
        widget = getattr(self, "tray_enabled_list", None)
        if widget is None:
            return
        total = sum(widget.sizeHintForRow(i) for i in range(widget.count()))
        capped = min(total, TRAY_VISIBLE_ROWS * TRAY_ROW_HEIGHT)
        widget.setFixedHeight(capped)
        widget.setVisible(widget.count() > 0)
        needs_scroll = total > capped
        widget.setVerticalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAsNeeded if needs_scroll
            else Qt.ScrollBarPolicy.ScrollBarAlwaysOff
        )

    def _tray_sync_switches(self):
        """同步「可添加」的开关状态。控件只建一次，切换时只改状态。

        不重建：重建会重置开关动画、让鼠标下的控件消失，若 connect 早于
        setChecked 还会造成递归。
        """
        ids = set(self._tray_ordered_ids())
        for entry_id, switch in getattr(self, "_tray_switches", {}).items():
            was_blocked = switch.blockSignals(True)
            try:
                switch.setChecked(entry_id in ids)
            finally:
                switch.blockSignals(was_blocked)

    def _on_tray_reordered(self):
        """拖动结束后落盘（内部拖动不发 rowsMoved，只能在 startDrag 之后取）。"""
        if getattr(self, "_tray_suppress_reorder", False):
            return
        widget = getattr(self, "tray_enabled_list", None)
        if widget is None:
            return
        ordered = [
            widget.item(i).data(Qt.ItemDataRole.UserRole) for i in range(widget.count())
        ]
        ordered = [i for i in ordered if i]
        if ordered and ordered != self._tray_item_ids():
            update_settings({"tray_items": ordered})

    # ===== 预设 / 自动任务的数据同步 =====

    def _preset_list(self):
        presets = load_settings().get("presets")
        return presets if isinstance(presets, list) else []

    def _auto_task_list(self):
        tasks = load_settings().get("auto_tasks")
        return tasks if isinstance(tasks, list) else []

    def _preset_sync(self):
        """重建预设卡片网格，并刷新自动任务的预设下拉。

        「无预设」永远第一张，「+」永远最后一张；中间是各预设。
        卡片是整体重建的 —— 它们的数量和名字随时会变，而重建一颗卡片比
        逐个增量更新简单得多（这里没有会吞掉动画状态的子控件）。
        """
        active_id = self.active_preset_id()          # None = 无预设
        host = getattr(self, "preset_flow_host", None)
        if host is not None:
            flow = host.flow()
            flow.removeAllWidgets()
            # removeAllWidgets 只是把控件从布局里**摘掉**，不会解除父子关系：
            # 被摘掉的卡片仍是可见的子控件，停在上一轮的位置上，于是每次重建
            # 都会在旧卡片上面再叠一层（表现为重影、错位的按钮）。必须显式销毁。
            self._destroy_preset_cards(host)
            cards = []
            baseline_card = self._make_baseline_card(host, active_id is None)
            flow.addWidget(baseline_card)
            cards.append(baseline_card)
            for preset in self._preset_list():
                card = self._make_preset_card(
                    preset, host, preset.get("id") == active_id)
                flow.addWidget(card)
                cards.append(card)
            self._preset_cards = cards
            add_card = AddPresetCard(host)
            add_card.clicked.connect(self._preset_add)
            flow.addWidget(add_card)
            host.refresh_height()
        self._auto_task_sync()
        self._sync_memory_toggle_availability()
        # 顶部指示条跟着走 —— _preset_sync 有几条被直接调用的路径（应用后延时刷新）
        if hasattr(self, "_update_preset_banner"):
            self._update_preset_banner()

    @staticmethod
    def _destroy_preset_cards(host):
        for child in host.findChildren(QWidget):
            if isinstance(child, (PresetCard, AddPresetCard)):
                child.setParent(None)
                child.deleteLater()

    def _tray_preset_ids(self, presets=None):
        settings = load_settings()
        preset_list = settings.get("presets") if presets is None else presets
        return normalize_tray_preset_ids(settings.get("tray_presets"), preset_list)

    def _tray_card_options(self, preset_id, presets=None, tray_ids=None):
        """构造 PresetCard 托盘开关参数，避免基准卡与普通预设卡重复判定。"""
        preset_list = self._preset_list() if presets is None else presets
        enabled_ids = self._tray_preset_ids(preset_list) if tray_ids is None else tray_ids
        in_tray = preset_id in enabled_ids
        can_enable = can_enable_tray_preset(preset_id, enabled_ids, preset_list)
        tooltip = (
            "" if (in_tray or can_enable)
            else f"托盘最多添加 {TRAY_PRESET_LIMIT} 个预设，请先关闭一个已有选项"
        )
        return {
            "in_tray": in_tray,
            "tray_toggle_enabled": in_tray or can_enable,
            "tray_tooltip": tooltip,
        }

    def _make_baseline_card(self, parent, active):
        """「无预设」= 不用任何预设的普通状态。

        它自身不存值 —— 点它的「应用」是退回到套预设之前的那份值（快照）。
        没有快照（还没套过预设）时按钮置灰。
        """
        snapshot = load_settings().get("preset_snapshot")
        has_snapshot = bool(
            isinstance(snapshot, dict)
            and (snapshot.get("values") or snapshot.get("hdr_values"))
        )
        caption = "不使用任何预设"
        card = PresetCard(BASELINE_PRESET_ID, "无预设", caption, parent,
                          apply_enabled=has_snapshot or not active, editable=False,
                          active=active, managed=False,
                          **self._tray_card_options(BASELINE_PRESET_ID))
        if has_snapshot:
            source = snapshot.get("source") or "预设"
            card.setToolTip(f"点「应用」退回套用「{source}」之前的状态\n"
                            f"{snapshot.get('at') or ''}")
        elif not active:
            card.setToolTip("点「应用」退出当前预设，切回「无预设」")
        else:
            card.setToolTip("当前未应用任何预设")
        card.apply_requested.connect(lambda _pid: self._preset_restore_baseline())
        card.tray_toggled.connect(self._preset_toggle_tray)
        return card

    def _make_preset_card(self, preset, parent, active=False):
        preset_id = preset.get("id")
        options = normalize_preset_options(preset.get("options"))
        values = filter_values_by_preset_options(preset.get("values") or {}, options)
        hdr_pic = _filter_hdr_picture_values(preset.get("hdr_values") or {}, options)
        item_count = len(set(values) | set(hdr_pic))
        caption = f"{item_count} 项设置"
        enabled_groups = sum(1 for v in options.values() if v)
        if enabled_groups < len(PRESET_OPTION_GROUPS):
            caption = f"{caption} · 已选 {enabled_groups}/{len(PRESET_OPTION_GROUPS)} 类"
        sound_label = preset_sound_output_label(values)
        if sound_label:
            caption = f"{caption} · 声音: {sound_label}"
        card = PresetCard(preset_id, preset.get("name") or preset_id,
                          caption, parent, active=active,
                          **self._tray_card_options(preset_id))
        card.apply_requested.connect(self._preset_apply)
        card.options_requested.connect(self._preset_options)
        card.rename_requested.connect(self._preset_rename)
        card.delete_requested.connect(self._preset_delete)
        card.tray_toggled.connect(self._preset_toggle_tray)
        return card

    def _preset_sync_tray_switches(self, presets=None, tray_ids=None):
        """就地更新现有预设卡片的「在托盘显示」开关，不销毁重建卡片。"""
        preset_list = self._preset_list() if presets is None else presets
        enabled_ids = self._tray_preset_ids(preset_list) if tray_ids is None else tray_ids
        cards = list(getattr(self, "_preset_cards", ()))
        if not cards:
            host = getattr(self, "preset_flow_host", None)
            if host is not None:
                flow = host.flow()
                for idx in range(flow.count()):
                    widget = flow.itemAt(idx).widget()
                    if isinstance(widget, PresetCard):
                        cards.append(widget)
        for card in cards:
            opts = self._tray_card_options(
                card.preset_id, presets=preset_list, tray_ids=enabled_ids
            )
            card.set_tray_state(
                in_tray=opts["in_tray"],
                tray_toggle_enabled=opts["tray_toggle_enabled"],
                tray_tooltip=opts["tray_tooltip"],
            )

    def _preset_toggle_tray(self, preset_id, enabled):
        presets = self._preset_list()
        tray_ids = self._tray_preset_ids(presets)
        if enabled:
            if not can_enable_tray_preset(preset_id, tray_ids, presets):
                self.log(f"托盘最多添加 {TRAY_PRESET_LIMIT} 个预设")
                self._preset_sync_tray_switches(presets=presets, tray_ids=tray_ids)
                return
            if preset_id not in tray_ids:
                tray_ids.append(preset_id)
        else:
            tray_ids = [item for item in tray_ids if item != preset_id]
        update_settings({"tray_presets": tray_ids})
        self._preset_sync_tray_switches(presets=presets, tray_ids=tray_ids)

    @staticmethod
    def _task_time(task, key, fallback):
        """任务里的 "HH:MM" 文本 -> QTime，坏值退回 fallback。"""
        text = str(task.get(key) or fallback)
        hour, _, minute = text.partition(":")
        try:
            return QTime(int(hour), int(minute))
        except ValueError:
            hour, _, minute = fallback.partition(":")
            return QTime(int(hour), int(minute))

    def _auto_task_preset_options(self):
        """下拉选项：第一项固定是「无预设」—— 那条任务表示这段时间不使用任何预设。"""
        options = [("无预设", BASELINE_PRESET_ID)]
        for preset in self._preset_list():
            options.append((preset.get("name") or preset.get("id"), preset.get("id")))
        return options

    @staticmethod
    def _clear_task_cards(layout):
        """销毁旧卡片 —— 只从布局里摘掉的话它们仍是可见子控件，会叠在新卡片上。"""
        while layout.count():
            item = layout.takeAt(0)
            widget = item.widget() if item is not None else None
            if widget is not None:
                widget.setParent(None)
                widget.deleteLater()

    def _auto_task_sync(self):
        """重建任务卡片。卡片本身就是列表，没有独立的列表控件。"""
        host = getattr(self, "auto_task_cards_host", None)
        if host is None:
            return
        tasks = self._auto_task_list()
        editing_id = getattr(self, "_auto_task_editing_id", None)
        existing_cards = getattr(self, "_auto_task_cards", [])
        if any(getattr(card, "_picking_time", False) for card in existing_cards) or any(
            card.is_editing()
            and card.task_id == editing_id
            and any(task.get("id") == card.task_id for task in tasks)
            for card in existing_cards
        ):
            self._auto_task_sync_deferred = True
            return
        self._auto_task_sync_deferred = False
        layout = self.auto_task_cards_layout
        self._clear_task_cards(layout)
        options = self._auto_task_preset_options()
        cards = []
        for task in tasks:
            card = AutoTaskCard(task.get("id"),
                                self._task_time(task, "start", "08:00"),
                                self._task_time(task, "end", "10:00"),
                                task.get("preset_id"), options,
                                enabled=task.get("enabled", True),
                                options=task.get("options"), parent=host)
            card.saved.connect(self._auto_task_save)
            card.deleted.connect(self._auto_task_delete)
            card.enabled_changed.connect(self._auto_task_set_enabled)
            card.options_requested.connect(self._auto_task_options)
            card.editing_changed.connect(self._auto_task_editing_changed)
            layout.addWidget(card)
            cards.append(card)
        self._auto_task_cards = cards
        for card in cards:
            if card.task_id == editing_id:
                card.set_editing(True)      # 刚新建的那条直接进编辑态
        add_card = AddTaskCard(host)
        add_card.clicked.connect(self._auto_task_add)
        layout.addWidget(add_card)


    def _sync_memory_toggle_availability(self):
        """有预设生效时记忆与 HDR 跟随暂停：开关置灰、文案追加括号说明并附 tooltip。

        不只是"不能点"——要让人知道为什么。预设和记忆本来就在管同一件事。
        """
        suspended = bool(self.active_preset_id())
        suffix = "（当前已使用预设，不允许启用记忆）" if suspended else ""
        title_label_attrs = {
            "chk_hdr_local_dimming_memory": "ld_memory_title_label",
            "chk_hdr_picture_mode_follow": "hdr_picture_mode_follow_title_label",
        }
        for attr, base_label in (
            ("chk_hdr_local_dimming_memory", "HDR/SDR 分区控光记忆"),
            ("chk_hdr_picture_mode_follow", "HDR 切换时保持当前画面模式"),
            ("chk_freesync_mode_memory", "FreeSync Pro 模式记忆"),
        ):
            checkbox = getattr(self, attr, None)
            if checkbox is None:
                continue
            checkbox.setEnabled(not suspended)
            # SwitchButton 的 setText 是开/关文字，不能直接覆盖，后缀加在标题标签上。
            title_attr = title_label_attrs.get(attr)
            title_label = getattr(self, title_attr, None) if title_attr else None
            if title_label is not None:
                title_label.setText(f"{base_label}{suffix}")
            else:
                checkbox.setText(f"{base_label}{suffix}")
            checkbox.setToolTip(MEMORY_TAKEOVER_HINT)

    def _reload_hdr_target_displays(self):
        """重新枚举显示器并重建「HDR 状态来源」下拉。

        建页面时调一次，之后每次**展开下拉前**再调一次 —— 显示器是运行期会变的
        （中途插拔、开机后才接上），不重来一遍用户就得重启才能选到它。
        重建时屏蔽信号：程序化改 currentIndex 不能被当成"用户选了别的屏"。
        """
        combo = getattr(self, "hdr_target_combo", None)
        if combo is None:
            return
        try:
            displays = list_windows_displays()
        except Exception as error:
            # 枚举是 Win32 调用：失败只让步手动指定，不能带走设置页，也不能清掉已有选择
            self.log(f"枚举显示器失败，目标屏只能手动指定：{error}")
            displays = []
        configured = load_settings().get("hdr_target_display_id", "") or ""
        ids = [""]
        labels = ["自动识别"]
        for display in displays:
            ids.append(display["device_id"])
            labels.append(display["label"])
        if configured and configured not in ids:
            ids.append(configured)
            labels.append("显示器已断开")

        previous_ids = getattr(self, "_hdr_target_display_ids", [""])
        index = combo.currentIndex()
        selected = previous_ids[index] if 0 <= index < len(previous_ids) else ""
        if selected not in ids:
            selected = configured if configured in ids else ""

        blocked = combo.blockSignals(True)
        try:
            combo.clear()
            for label in labels:
                combo.addItem(label)
            self._hdr_target_display_ids = ids
            combo.setCurrentIndex(ids.index(selected))
        finally:
            combo.blockSignals(blocked)
        self._fit_hdr_target_combo_width()
        # 枚举结果同时用来解析"要读哪块屏"，HDR 轮询直接用这份缓存，不再自己枚举
        self._hdr_target_displays = displays
        self._apply_hdr_target_resolution()
        self._update_hdr_memory_status_label()

    def _fit_hdr_target_combo_width(self):
        """按最长一项定宽：写死 300 装不下 "XMI3009 · 屏幕 1" 这类文案。"""
        combo = getattr(self, "hdr_target_combo", None)
        if combo is None:
            return
        metrics = QFontMetrics(combo.font())
        widest = max((metrics.horizontalAdvance(combo.itemText(i))
                      for i in range(combo.count())), default=0)
        combo.setFixedWidth(min(420, max(300, widest + 48)))

    def _open_scan_settings(self):
        """打开「扫描设置」：勾选强制参与扫描的网卡 + 手输强制网段。"""
        try:
            records = enumerate_windows_adapter_addresses()
        except Exception as error:
            # 非 Windows / 枚举失败：仍然允许手输网段
            records = []
            self.log(f"读取网卡列表失败，只能手输网段：{error}")
        dialog = ScanSettingsDialog(records, load_settings(), self)
        try:
            accepted = dialog.exec()
            if accepted:
                devices = dialog.force_devices()
                blocked = dialog.block_devices()
                subnets = dialog.force_subnets()
                update_settings({
                    "scan_force_devices": devices,
                    "scan_block_devices": blocked,
                    "scan_force_subnets": subnets,
                })
                self.log(
                    f"扫描设置已保存：强制网卡={devices or '无'}，不扫描网卡={blocked or '无'}，"
                    f"强制网段={subnets or '无'}"
                )
        finally:
            dialog.deleteLater()

    def _preset_apply(self, preset_id):
        self.apply_preset_by_id(preset_id)

    def _preset_restore_baseline(self):
        if not self.has_preset_snapshot() and not self.active_preset_id():
            self.message_signal.emit("warn", "没有可恢复的状态", "还没有套用过预设")
            return
        self.restore_preset_snapshot()

    def _ask_preset_name(self, title, value=""):
        """Fluent 风格的命名对话框；取消或空名返回 None。"""
        dialog = PresetNameDialog(title, value, self)
        try:
            names = dialog.exec() and dialog.preset_name()
        finally:
            dialog.deleteLater()
        return names or None

    def _preset_add(self):
        """新建：先要名字，再以当前设备设置把它建出来并切为当前预设。

        没有"保存"按钮，所以创建必须在这一步完成；之后在画面页的调整会通过
        自动保存继续写进它。
        """
        name = self._ask_preset_name("新建预设")
        if not name:
            return
        self.create_preset_from_current(name)

    def _preset_options(self, preset_id):
        preset = find_preset(self._preset_list(), preset_id)
        if preset is None:
            return
        dialog = PresetOptionsDialog(
            preset.get("name") or preset_id,
            preset.get("options"),
            self,
        )
        try:
            accepted = dialog.exec()
            options = dialog.options() if accepted else None
        finally:
            dialog.deleteLater()
        if not accepted:
            return
        self.update_preset_options(preset_id, options)

    def _preset_rename(self, preset_id):
        presets = self._preset_list()
        preset = find_preset(presets, preset_id)
        if preset is None:
            return
        new_name = self._ask_preset_name("重命名预设", preset.get("name") or "")
        if not new_name:
            return
        others = [p for p in presets if p.get("id") != preset_id]
        preset["name"] = unique_name(others, new_name)
        update_settings({"presets": presets})
        self._preset_sync()

    def _preset_delete(self, preset_id):
        preset = find_preset(self._preset_list(), preset_id)
        if preset is None:
            return
        name = preset.get("name") or preset_id
        was_active = self.active_preset_id() == preset_id
        users = [t for t in self._auto_task_list() if t.get("preset_id") == preset_id]
        notes = []
        if was_active and self.has_preset_snapshot() and getattr(self, "adb_connected", False):
            notes.append("该预设当前正在使用，删除后将自动恢复为「无预设」状态。")
        if users:
            notes.append(f"有 {len(users)} 个自动任务在引用它，删除后那些任务不会再生效。")
        extra = "".join(f"\n\n{note}" for note in notes)
        box = MessageBox("删除预设", f"确定删除预设「{name}」吗？{extra}", self)
        try:
            accepted = box.exec()
        finally:
            box.deleteLater()
        if not accepted:
            return
        deleter = getattr(self, "delete_preset_by_id", None)
        if callable(deleter):
            deleter(preset_id)
            return
        presets = [p for p in self._preset_list() if p.get("id") != preset_id]
        tray_ids = [i for i in self._tray_preset_ids(presets) if i != preset_id]
        changes = {"presets": presets, "tray_presets": tray_ids}
        if was_active:
            changes["active_preset_id"] = None
        update_settings(changes)
        self.log(f"已删除预设「{name}」")
        self._preset_sync()

    # ===== 自动任务操作 =====

    def _auto_task_add(self):
        """新增一条，并让它直接进编辑态 —— 时间和预设都还没定，先给个默认值。"""
        tasks = self._auto_task_list()
        presets = self._preset_list()
        default_preset = presets[0].get("id") if presets else BASELINE_PRESET_ID
        created_id = new_id(tasks, "task")
        tasks.append({"id": created_id, "start": "08:00", "end": "10:00",
                      "preset_id": default_preset, "snapshot": None})
        update_settings({"auto_tasks": tasks})
        self._auto_task_editing_id = created_id
        self.log("已新增自动任务，设定好时间后点「保存」")
        self._auto_task_sync()

    def _auto_task_save(self, task_id, values):
        start = values.get("start")
        end = values.get("end")
        if start == end:
            self.message_signal.emit("warn", "时间段无效", "开始时间和结束时间不能相同")
            return
        tasks = self._auto_task_list()
        for task in tasks:
            if task.get("id") == task_id:
                task.update({"start": start, "end": end,
                             "preset_id": values.get("preset_id")})
        update_settings({"auto_tasks": tasks})
        self._auto_task_editing_id = None
        self.log(f"已保存自动任务 {start}–{end}")
        self._auto_task_sync()

    def _auto_task_editing_changed(self, task_id, editing):
        """同一时刻只允许一条任务在编辑：其余卡片的编辑按钮置灰。"""
        if editing:
            self._auto_task_editing_id = task_id
        for card in getattr(self, "_auto_task_cards", []):
            if card.task_id != task_id:
                card.action_button.setEnabled(not editing)
        if not editing and getattr(self, "_auto_task_sync_deferred", False):
            if getattr(self, "_auto_task_editing_id", None) == task_id:
                self._auto_task_editing_id = None
            self._auto_task_sync()

    def _auto_task_set_enabled(self, task_id, enabled):
        tasks = self._auto_task_list()
        for task in tasks:
            if task.get("id") == task_id:
                task["enabled"] = bool(enabled)
        update_settings({"auto_tasks": tasks})
        self.log(f"自动任务{'启用' if enabled else '停用'}: {task_id}")

    def _auto_task_options(self, task_id):
        task = next((t for t in self._auto_task_list() if t.get("id") == task_id), None)
        if task is None:
            return
        dialog = AutoTaskOptionsDialog(task.get("options"), self)
        try:
            if not dialog.exec():
                return
            options = dialog.options()
        finally:
            dialog.deleteLater()
        tasks = self._auto_task_list()
        for item in tasks:
            if item.get("id") == task_id:
                item["options"] = options
        update_settings({"auto_tasks": tasks})
        self.log("自动任务选项已保存")

    def _auto_task_delete(self, task_id):
        task = next((t for t in self._auto_task_list() if t.get("id") == task_id), None)
        if task is None:
            return
        box = MessageBox(
            "删除自动任务",
            f"确定删除 {task.get('start')}–{task.get('end')} 这个任务吗？",
            self,
        )
        try:
            accepted = box.exec()
        finally:
            box.deleteLater()
        if not accepted:
            return
        update_settings({"auto_tasks": [t for t in self._auto_task_list()
                                        if t.get("id") != task_id]})
        if getattr(self, "_auto_task_editing_id", None) == task_id:
            self._auto_task_editing_id = None
        self.log("已删除自动任务")
        self._auto_task_sync()


    def _make_tray_page(self):
        scroll = ScrollArea(self)
        scroll.setWidgetResizable(True)
        scroll.setStyleSheet("QScrollArea { border: none; background: transparent; }")

        container = QWidget()
        container.setObjectName("Container")
        container.setStyleSheet("#Container { background: transparent; }")
        layout = QVBoxLayout(container)
        layout.setContentsMargins(30, 20, 30, 20)
        layout.setSpacing(14)
        layout.setAlignment(Qt.AlignmentFlag.AlignTop)

        layout.addWidget(SubtitleLabel("托盘菜单", container))

        # ── 已加入（拖动 / ▲▼ 排序，行内 ✕ 移除）──
        enabled_card = SimpleCardWidget(container)
        enabled_layout = QVBoxLayout(enabled_card)
        enabled_layout.setContentsMargins(24, 18, 24, 18)
        enabled_layout.setSpacing(12)

        self.tray_enabled_title = SubtitleLabel("已加入", enabled_card)
        enabled_layout.addWidget(self.tray_enabled_title)

        self.tray_enabled_list = TrayItemList(enabled_card)
        self.tray_enabled_list.setToolTip("按住条目拖动可调整顺序")
        self.tray_enabled_list.remove_requested.connect(self._tray_remove_item)
        self.tray_enabled_list.move_requested.connect(self._tray_move_item)
        self.tray_enabled_list.reorder_finished.connect(self._on_tray_reordered)
        enabled_layout.addWidget(self.tray_enabled_list)

        self.tray_empty_hint = BodyLabel("还没有添加。从下面挑几个吧。", enabled_card)
        self.tray_empty_hint.setTextColor(QColor(120, 120, 120), QColor(255, 255, 255, 140))
        enabled_layout.addWidget(self.tray_empty_hint)
        layout.addWidget(enabled_card)

        # ── 可添加（只建一次）──
        available_card = SimpleCardWidget(container)
        available_layout = QVBoxLayout(available_card)
        available_layout.setContentsMargins(24, 18, 24, 18)
        available_layout.setSpacing(10)
        available_layout.addWidget(SubtitleLabel("可添加", available_card))

        rows_layout = QVBoxLayout()
        rows_layout.setSpacing(0)
        self._tray_switches = {}
        for entry in self.tray_entry_catalog():
            row = QWidget(available_card)
            row.setFixedHeight(TRAY_ROW_HEIGHT)
            row_layout = QHBoxLayout(row)
            row_layout.setContentsMargins(2, 0, 2, 0)
            row_layout.setSpacing(8)
            row_layout.addWidget(BodyLabel(entry["label"], row))
            row_layout.addStretch(1)
            switch = SwitchButton(row)
            switch.setOnText("开")
            switch.setOffText("关")
            switch.checkedChanged.connect(
                lambda checked, eid=entry["id"]: (
                    self._tray_add_item(eid) if checked else self._tray_remove_item(eid)
                )
            )
            row_layout.addWidget(switch)
            rows_layout.addWidget(row)
            self._tray_switches[entry["id"]] = switch
        available_layout.addLayout(rows_layout)
        layout.addWidget(available_card)

        self.tray_menu_page_container = container
        self._tray_sync_both()
        scroll.setWidget(container)
        return scroll

    # ===== 预设模式页 =====

    def _make_preset_page(self):
        scroll = ScrollArea(self)
        scroll.setWidgetResizable(True)
        scroll.setStyleSheet("QScrollArea { border: none; background: transparent; }")

        container = QWidget()
        container.setObjectName("Container")
        container.setStyleSheet("#Container { background: transparent; }")
        layout = QVBoxLayout(container)
        layout.setContentsMargins(30, 20, 30, 20)
        layout.setSpacing(14)
        layout.setAlignment(Qt.AlignmentFlag.AlignTop)

        layout.addWidget(SubtitleLabel("预设模式", container))
        hint = CaptionLabel(
            "「无预设」表示不使用任何预设；应用某个预设后，它在画面、游戏、屏幕灯或音频中的改动会自动保存进它；"
            "点击「选项」可选择该预设要保存和接管的大项范围。",
            container,
        )
        hint.setWordWrap(True)
        layout.addWidget(hint)

        # 卡片网格：FlowLayout 按窗口宽度自动换行，高度由 FlowContainer 透出
        self.preset_flow_host = FlowContainer(container)
        layout.addWidget(self.preset_flow_host)
        layout.addStretch(1)

        scroll.setWidget(container)
        return scroll

    # ===== 自动任务页 =====

    def _make_auto_task_page(self):
        scroll = ScrollArea(self)
        scroll.setWidgetResizable(True)
        scroll.setStyleSheet("QScrollArea { border: none; background: transparent; }")

        container = QWidget()
        container.setObjectName("Container")
        container.setStyleSheet("#Container { background: transparent; }")
        layout = QVBoxLayout(container)
        layout.setContentsMargins(30, 20, 30, 20)
        layout.setSpacing(12)
        layout.setAlignment(Qt.AlignmentFlag.AlignTop)

        layout.addWidget(SubtitleLabel("自动任务", container))
        if sys.platform == "win32":
            # 控制器在页面构造之后初始化，再由主窗口 bind；卡片不拥有其生命周期。
            self._program320_card = Program320Card(container)
            layout.addWidget(self._program320_card)
            layout.addWidget(self._program320_card.create_launch_card(container))

        layout.addWidget(SubtitleLabel("时间段任务", container))
        hint = CaptionLabel(
            "在指定时间段内自动套用某个预设，时段结束时还原成进入时段前的设置。"
            "每天重复；多个任务时段重叠时，靠下的那个生效。"
            "「套用预设」选「无预设」表示这段时间内不使用任何预设。",
            container,
        )
        hint.setWordWrap(True)
        layout.addWidget(hint)

        # 卡片即列表：一行一张，最后一张是「+」
        self.auto_task_cards_host = QWidget(container)
        self.auto_task_cards_layout = QVBoxLayout(self.auto_task_cards_host)
        self.auto_task_cards_layout.setContentsMargins(0, 0, 0, 0)
        self.auto_task_cards_layout.setSpacing(12)
        layout.addWidget(self.auto_task_cards_host)
        layout.addStretch(1)

        scroll.setWidget(container)
        return scroll


    def _make_tools_page(self):
        scroll = ScrollArea(self)
        scroll.setWidgetResizable(True)
        scroll.setStyleSheet("QScrollArea { border: none; background: transparent; }")

        container = QWidget()
        container.setObjectName("Container")
        container.setStyleSheet("#Container { background: transparent; }")
        layout = QVBoxLayout(container)
        layout.setContentsMargins(40, 30, 40, 30)
        layout.setSpacing(20)
        layout.setAlignment(Qt.AlignmentFlag.AlignTop)



        title = SubtitleLabel("工具与设置", container)

        layout.addWidget(title)

        grid = QGridLayout()
        grid.setSpacing(20)

        # ADB Command Card
        card1 = SimpleCardWidget(container)
        c1_lay = QVBoxLayout(card1)
        c1_lay.setContentsMargins(20, 20, 20, 20)
        c1_lay.setSpacing(10)
        
        self._add_icon_title(c1_lay, FIF.COMMAND_PROMPT, "ADB 命令行工具", card1)
        
        lbl_c1_desc = BodyLabel("打开使用本软件独立 ADB 服务的 Windows 命令行，或直接进入当前显示器的交互式 ADB Shell。", card1)
        lbl_c1_desc.setWordWrap(True)

        c1_lay.addWidget(lbl_c1_desc)

        adb_button_row = QHBoxLayout()
        adb_button_row.setSpacing(10)
        btn_adb_cmd = PushButton(FIF.COMMAND_PROMPT, "打开 ADB CMD", card1)
        btn_adb_cmd.clicked.connect(self._open_adb_cmd)
        adb_button_row.addWidget(btn_adb_cmd)
        btn_adb_shell = PrimaryPushButton(FIF.COMMAND_PROMPT, "进入 ADB Shell", card1)
        btn_adb_shell.clicked.connect(self._open_shell)
        adb_button_row.addWidget(btn_adb_shell)
        c1_lay.addLayout(adb_button_row)
        grid.addWidget(card1, 0, 0)

        # APK Install Card
        card2 = SimpleCardWidget(container)
        c2_lay = QVBoxLayout(card2)
        c2_lay.setContentsMargins(20, 20, 20, 20)
        c2_lay.setSpacing(10)
        
        self._add_icon_title(c2_lay, FIF.APPLICATION, "安装 APK 软件包", card2)
        
        lbl_c2_desc = BodyLabel("通过无线 ADB 安全、静默地向您的显示器安装第三方的 Android APK 应用软件包，支持完整的安装状态回执提示。", card2)
        lbl_c2_desc.setWordWrap(True)

        c2_lay.addWidget(lbl_c2_desc)

        btn_c2 = PrimaryPushButton(FIF.APPLICATION, "选择并安装应用", card2)
        btn_c2.clicked.connect(self._install_apk)
        c2_lay.addWidget(btn_c2)
        grid.addWidget(card2, 0, 1)

        # Software Settings Card
        card3 = SimpleCardWidget(container)
        c3_lay = QVBoxLayout(card3)
        c3_lay.setContentsMargins(20, 20, 20, 20)
        c3_lay.setSpacing(15)
        
        self._add_icon_title(c3_lay, FIF.SETTING, "软件设置", card3)
        
        close_behavior_layout = QHBoxLayout()
        close_behavior_layout.setSpacing(15)
        
        lbl_close_behavior = BodyLabel("窗口关闭行为:", card3)
        lbl_close_behavior.setFixedWidth(120)
        close_behavior_layout.addWidget(lbl_close_behavior)
        
        self.btn_setting_tray = ToggleButton("最小化到托盘", card3)
        self.btn_setting_exit = ToggleButton("直接退出程序", card3)
        
        self.btn_setting_tray.setCheckable(True)
        self.btn_setting_exit.setCheckable(True)
        self.btn_setting_tray.setFixedWidth(120)
        self.btn_setting_exit.setFixedWidth(120)
        
        close_behavior_layout.addWidget(self.btn_setting_tray)
        close_behavior_layout.addWidget(self.btn_setting_exit)
        close_behavior_layout.addStretch()
        
        c3_lay.addLayout(close_behavior_layout)
        
        # Load settings
        settings = load_settings()
        
        # Theme Row
        theme_layout = QHBoxLayout()
        theme_layout.setSpacing(15)
        
        lbl_theme = BodyLabel("应用主题:", card3)
        lbl_theme.setFixedWidth(120)
        theme_layout.addWidget(lbl_theme)
        
        self.theme_combo = ComboBox(card3)
        self.theme_combo.addItems(["跟随系统", "深色模式", "浅色模式"])
        self.theme_combo.setFixedWidth(255)
        theme_layout.addWidget(self.theme_combo)
        theme_layout.addStretch()
        
        c3_lay.addLayout(theme_layout)
        
        # Set initial theme index
        theme_val = settings.get("theme", "dark")
        if theme_val == "auto":
            self.theme_combo.setCurrentIndex(0)
        elif theme_val == "dark":
            self.theme_combo.setCurrentIndex(1)
        else:
            self.theme_combo.setCurrentIndex(2)
            
        def on_theme_changed(index):
            if index == 0:
                theme_str = "auto"
            elif index == 1:
                theme_str = "dark"
            else:
                theme_str = "light"

            apply_theme_mode(theme_str)
            update_settings({"theme": theme_str})
            
        self.theme_combo.currentIndexChanged.connect(on_theme_changed)
        
        behavior = settings.get("close_behavior", "tray")
        if behavior == "tray":
            self.btn_setting_tray.setChecked(True)
        else:
            self.btn_setting_exit.setChecked(True)
            
        def on_choose_tray():
            self.btn_setting_tray.setChecked(True)
            self.btn_setting_exit.setChecked(False)
            update_settings({"close_behavior": "tray"})
            self._update_hdr_memory_status_label()
            
        def on_choose_exit():
            self.btn_setting_tray.setChecked(False)
            self.btn_setting_exit.setChecked(True)
            update_settings({"close_behavior": "exit"})
            self._update_hdr_memory_status_label()
            
        self.btn_setting_tray.clicked.connect(on_choose_tray)
        self.btn_setting_exit.clicked.connect(on_choose_exit)
        
        # Auto-start minimized
        autostart_layout = QHBoxLayout()
        autostart_layout.setSpacing(15)
        self.chk_autostart = CheckBox("开机自动启动并最小化到托盘", card3)
        self.chk_autostart.setChecked(settings.get("autostart", False))
        self.chk_autostart.stateChanged.connect(self._toggle_autostart)
        autostart_layout.addWidget(self.chk_autostart)
        autostart_layout.addStretch()
        c3_lay.addLayout(autostart_layout)

        lbl_tip = CaptionLabel("* 提示：当选择最小化到托盘时，关闭窗口会使程序在后台默默运行，可通过任务栏右下角的托盘图标随时恢复或退出。", card3)
        lbl_tip.setTextColor(QColor(120, 120, 120), QColor(255, 255, 255, 140))
        c3_lay.addWidget(lbl_tip)

        # ── 快捷键松手后生效（倒计时）──
        # 位置对齐 macOS 版 ToolsView：在「软件设置」段里、其它设置之后用一条
        # Divider 隔开，然后是开关 + 时长滑杆。
        # 分隔线。qfluentwidgets 里没有 Divider 控件，用一条 1px 细线代替；
        # 颜色取中性灰 + 透明度，深浅色主题下都成立，不必按主题分支。
        countdown_separator = QFrame(card3)
        countdown_separator.setFixedHeight(1)
        countdown_separator.setStyleSheet(
            "background-color: rgba(127, 127, 127, 60); border: none;")
        c3_lay.addWidget(countdown_separator)

        countdown_row = QHBoxLayout()
        countdown_row.setSpacing(12)
        self.chk_hotkey_countdown = CheckBox("快捷键松手后生效（倒计时）", card3)
        self.chk_hotkey_countdown.setChecked(settings.get("hotkey_countdown_enabled", True))
        self.chk_hotkey_countdown.stateChanged.connect(self._toggle_hotkey_countdown)
        countdown_row.addWidget(self.chk_hotkey_countdown)
        countdown_row.addStretch(1)
        c3_lay.addLayout(countdown_row)

        # 时长。滑杆是整数控件，用「十分之一秒」当单位（2~30 即 0.2~3.0 秒），
        # 范围与步长对齐 macOS 版的 0.2...3.0 / step 0.1。
        self.countdown_seconds_row = QWidget(card3)
        seconds_layout = QHBoxLayout(self.countdown_seconds_row)
        seconds_layout.setContentsMargins(0, 0, 0, 0)
        seconds_layout.setSpacing(12)
        seconds_layout.addWidget(BodyLabel("倒计时时长", self.countdown_seconds_row))

        self.countdown_seconds_slider = NoWheelSlider(
            Qt.Orientation.Horizontal, self.countdown_seconds_row)
        self.countdown_seconds_slider.setRange(2, 30)
        self.countdown_seconds_slider.setSingleStep(1)
        try:
            _countdown_seconds = float(settings.get("hotkey_countdown_seconds", 0.8))
        except (TypeError, ValueError):
            _countdown_seconds = 0.8
        self.countdown_seconds_slider.setValue(
            max(2, min(30, round(_countdown_seconds * 10))))
        seconds_layout.addWidget(self.countdown_seconds_slider)

        self.countdown_seconds_label = BodyLabel("", self.countdown_seconds_row)
        self.countdown_seconds_label.setFixedWidth(56)
        self.countdown_seconds_label.setAlignment(
            Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        seconds_layout.addWidget(self.countdown_seconds_label)
        c3_lay.addWidget(self.countdown_seconds_row)

        def _sync_countdown_seconds_label(tenths):
            self.countdown_seconds_label.setText(f"{tenths / 10:.1f} 秒")

        def _commit_countdown_seconds():
            # 写配置不是写设备：不用查连接、不走 ADB 事务，去抖后直接落盘
            update_settings({
                "hotkey_countdown_seconds": self.countdown_seconds_slider.value() / 10.0,
            })

        self._countdown_seconds_timer = QTimer(card3)
        self._countdown_seconds_timer.setSingleShot(True)
        self._countdown_seconds_timer.setInterval(300)
        self._countdown_seconds_timer.timeout.connect(_commit_countdown_seconds)
        self.countdown_seconds_slider.valueChanged.connect(_sync_countdown_seconds_label)
        self.countdown_seconds_slider.valueChanged.connect(
            lambda _v: self._countdown_seconds_timer.start())
        _sync_countdown_seconds_label(self.countdown_seconds_slider.value())

        self._sync_countdown_enabled_ui(
            settings.get("hotkey_countdown_enabled", True))

        # HDR/SDR 分区控光记忆（开关/状态来源/状态行）已移到画面页
        # 精密控光行右侧的「自动控光设置」展开面板里。

        freesync_memory_layout = QHBoxLayout()
        freesync_memory_layout.setSpacing(15)
        self.chk_freesync_mode_memory = CheckBox(
            "FreeSync Pro 模式记忆", card3)
        self.chk_freesync_mode_memory.setChecked(settings.get("freesync_mode_memory_enabled", False))
        self.chk_freesync_mode_memory.stateChanged.connect(self._toggle_freesync_mode_memory)
        freesync_memory_layout.addWidget(self.chk_freesync_mode_memory)
        freesync_memory_layout.addStretch()
        c3_lay.addLayout(freesync_memory_layout)

        self.freesync_memory_status_label = CaptionLabel("FreeSync 模式记忆：未启用", card3)
        self.freesync_memory_status_label.setTextColor(QColor(120, 120, 120), QColor(255, 255, 255, 140))
        c3_lay.addWidget(self.freesync_memory_status_label)

        crosshair_memory_layout = QHBoxLayout()
        crosshair_memory_layout.setSpacing(15)
        self.chk_crosshair_game_mode_only = CheckBox("准星仅在游戏模式下生效", card3)
        self.chk_crosshair_game_mode_only.setChecked(self._crosshair_game_mode_only_enabled())
        self.chk_crosshair_game_mode_only.stateChanged.connect(self._toggle_crosshair_game_mode_only)
        crosshair_memory_layout.addWidget(self.chk_crosshair_game_mode_only)
        crosshair_memory_layout.addStretch()
        c3_lay.addLayout(crosshair_memory_layout)

        self.crosshair_mode_status_label = CaptionLabel("", card3)
        self.crosshair_mode_status_label.setTextColor(QColor(120, 120, 120), QColor(255, 255, 255, 140))
        c3_lay.addWidget(self.crosshair_mode_status_label)
        self._update_crosshair_mode_status_label()

        volume_osd_layout = QHBoxLayout()
        volume_osd_layout.setSpacing(15)
        self.chk_show_volume_osd = CheckBox("调节显示器音量时显示音量条", card3)
        self.chk_show_volume_osd.setChecked(bool(settings.get("show_volume_osd", False)))
        self.chk_show_volume_osd.stateChanged.connect(self._toggle_show_volume_osd)
        volume_osd_layout.addWidget(self.chk_show_volume_osd)
        volume_osd_layout.addStretch()
        c3_lay.addLayout(volume_osd_layout)

        grid.addWidget(card3, 2, 0, 1, 2)

        # 4K UI Card
        card5 = SimpleCardWidget(container)
        c5_lay = QVBoxLayout(card5)
        c5_lay.setContentsMargins(20, 20, 20, 20)
        c5_lay.setSpacing(10)

        self._add_icon_title(c5_lay, FIF.FIT_PAGE, "4K UI 模式", card5)

        lbl_c5_desc = BodyLabel("将显示器 UI 分辨率提升至 3840×2160，DPI 设为 640。开启或关闭后显示器将自动重启。", card5)
        lbl_c5_desc.setWordWrap(True)

        c5_lay.addWidget(lbl_c5_desc)

        self.chk_4k = CheckBox("启用 4K UI", card5)
        self.chk_4k.stateChanged.connect(self._toggle_4k_ui)
        c5_lay.addWidget(self.chk_4k)

        grid.addWidget(card5, 1, 0, 1, 1)

        # ADB Guardian Card
        card6 = SimpleCardWidget(container)
        c6_lay = QVBoxLayout(card6)
        c6_lay.setContentsMargins(20, 20, 20, 20)
        c6_lay.setSpacing(10)

        self._add_icon_title(c6_lay, FIF.VPN, "ADB 保活守护", card6)

        lbl_c6_desc = BodyLabel("部署电视端 AdbGuardian，重启、待机或唤醒后自动恢复无线 ADB，并保持 5555 端口可用。", card6)
        lbl_c6_desc.setWordWrap(True)

        c6_lay.addWidget(lbl_c6_desc)

        self.guardian_status_label = BodyLabel("状态：未检测", card6)

        c6_lay.addWidget(self.guardian_status_label)

        guardian_btn_row = QHBoxLayout()
        guardian_btn_row.setSpacing(8)
        btn_guardian_check = PushButton(FIF.SEARCH, "检测状态", card6)
        btn_guardian_check.clicked.connect(self._check_guardian_status)
        guardian_btn_row.addWidget(btn_guardian_check)

        btn_guardian_deploy = PrimaryPushButton(FIF.APPLICATION, "部署/修复", card6)
        btn_guardian_deploy.clicked.connect(self._deploy_guardian)
        guardian_btn_row.addWidget(btn_guardian_deploy)

        btn_guardian_start = PushButton(FIF.CONNECT, "启动保活", card6)
        btn_guardian_start.clicked.connect(self._start_guardian)
        guardian_btn_row.addWidget(btn_guardian_start)
        guardian_btn_row.addStretch(1)
        c6_lay.addLayout(guardian_btn_row)

        grid.addWidget(card6, 1, 1, 1, 1)

        # Global Hotkey Settings Card
        card4 = SimpleCardWidget(container)
        c4_lay = QVBoxLayout(card4)
        c4_lay.setContentsMargins(20, 20, 20, 20)
        c4_lay.setSpacing(15)
        
        self._add_icon_title(c4_lay, FIF.TAG, "自定义全局快捷键", card4)
        
        lbl_c4_desc = BodyLabel("为所有带档位切换的功能提供自定义全局快捷键支持。支持后台/游戏中静默控制，设置完成后自动弹出系统原生气泡通知。", card4)
        lbl_c4_desc.setWordWrap(True)

        c4_lay.addWidget(lbl_c4_desc)
        
        self.hotkey_combos = {}
        self.adjust_hotkey_rows = []
        hotkeys_settings = settings.get("hotkeys", {})
        adjust_hotkeys_settings = settings.get("adjust_hotkeys", [])
        
        actions_list = [
            ("picture_mode_cycle", "画面模式 循环切换"),
            ("local_dimming_cycle", "精密控光 循环切换"),
            ("local_dimming_toggle_off", "精密控光 开关切换"),
            ("color_space_cycle", "色域 循环切换"),
            ("color_temp_cycle", "色温 循环切换"),
            ("response_time_cycle", "响应时间 循环切换"),
            ("memc_cycle", "运动补偿 循环切换"),
            ("freesync_toggle", "FreeSync 开关切换"),
            ("input_source_hdmi1", "信号源 切至 HDMI 1"),
            ("input_source_hdmi2", "信号源 切至 HDMI 2"),
            ("input_source_dp", "信号源 切至 DP"),
            ("input_source_usbc", "信号源 切至 USB-C"),
            ("sound_output_cycle", "声音输出 循环切换"),
            ("volume_mute_toggle", "静音 开关切换"),
        ]
        if sys.platform == "win32":
            # 与其他动作一样，未出现在配置中时默认为「无」，不抢占用户热键。
            actions_list.extend(PROGRAM320_HOTKEY_ACTIONS)
        
        def add_hotkey_row(row_layout_parent, label_text, action_name):
            row_layout = QHBoxLayout()
            row_layout.setSpacing(15)
            
            lbl = BodyLabel(label_text, card4)
            lbl.setFixedWidth(180)
            row_layout.addWidget(lbl)
            
            mod_combo = ComboBox(card4)
            mod_combo.addItems(HOTKEY_MODIFIERS)
            mod_combo.setFixedWidth(130)
            
            key_combo = ComboBox(card4)
            key_combo.addItems(HOTKEY_KEYS)
            key_combo.setFixedWidth(100)
            
            row_layout.addWidget(mod_combo)
            row_layout.addWidget(key_combo)
            row_layout.addStretch()
            row_layout_parent.addLayout(row_layout)
            
            hk_conf = hotkeys_settings.get(action_name, {"modifier": "无", "key": "无"})
            mod_idx = mod_combo.findText(hk_conf.get("modifier", "无"))
            if mod_idx >= 0: mod_combo.setCurrentIndex(mod_idx)
            key_idx = key_combo.findText(hk_conf.get("key", "无"))
            if key_idx >= 0: key_combo.setCurrentIndex(key_idx)
            
            self.hotkey_combos[action_name] = (mod_combo, key_combo)
            
        for act_name, label_txt in actions_list:
            add_hotkey_row(c4_lay, label_txt, act_name)

        adjust_title = BodyLabel("可调参数快捷键", card4)

        c4_lay.addWidget(adjust_title)

        param_keys = list(ADJUSTABLE_HOTKEY_PARAMS.keys())
        param_labels = [ADJUSTABLE_HOTKEY_PARAMS[k]["label"] for k in param_keys]

        def add_adjust_hotkey_row(rule=None):
            rule = rule or {
                "param": "backlight",
                "direction": "increase",
                "step": ADJUSTABLE_HOTKEY_PARAMS["backlight"]["step"],
                "modifier": "无",
                "key": "无",
            }
            row_widget = QWidget(card4)
            row_layout = QHBoxLayout(row_widget)
            row_layout.setContentsMargins(0, 0, 0, 0)
            row_layout.setSpacing(8)

            param_combo = ComboBox(row_widget)
            param_combo.addItems(param_labels)
            param_combo.setFixedWidth(120)
            param_idx = param_keys.index(rule.get("param")) if rule.get("param") in param_keys else 0
            param_combo.setCurrentIndex(param_idx)

            direction_combo = ComboBox(row_widget)
            direction_combo.addItems(["增加", "减少"])
            direction_combo.setFixedWidth(70)
            direction_combo.setCurrentIndex(1 if rule.get("direction") == "decrease" else 0)

            step_edit = LineEdit(row_widget)
            step_edit.setFixedWidth(54)
            step_edit.setText(str(rule.get("step", ADJUSTABLE_HOTKEY_PARAMS[param_keys[param_idx]].get("step", 1))))
            step_edit.setPlaceholderText("步进")

            mod_combo = ComboBox(row_widget)
            mod_combo.addItems(HOTKEY_MODIFIERS)
            mod_combo.setFixedWidth(120)
            mod_idx = mod_combo.findText(rule.get("modifier", "无"))
            if mod_idx >= 0:
                mod_combo.setCurrentIndex(mod_idx)

            key_combo = ComboBox(row_widget)
            key_combo.addItems(HOTKEY_KEYS)
            key_combo.setFixedWidth(82)
            key_idx = key_combo.findText(rule.get("key", "无"))
            if key_idx >= 0:
                key_combo.setCurrentIndex(key_idx)

            delete_btn = PushButton("删除", row_widget)
            delete_btn.setFixedWidth(58)

            row_layout.addWidget(param_combo)
            row_layout.addWidget(direction_combo)
            row_layout.addWidget(step_edit)
            row_layout.addWidget(mod_combo)
            row_layout.addWidget(key_combo)
            row_layout.addWidget(delete_btn)
            row_layout.addStretch(1)
            insert_before = getattr(self, "adjust_hotkey_add_button", None)
            insert_index = c4_lay.indexOf(insert_before) if insert_before else -1
            if insert_index >= 0:
                c4_lay.insertWidget(insert_index, row_widget)
            else:
                c4_lay.addWidget(row_widget)

            row_ref = {
                "widget": row_widget,
                "param": param_combo,
                "direction": direction_combo,
                "step": step_edit,
                "modifier": mod_combo,
                "key": key_combo,
            }
            self.adjust_hotkey_rows.append(row_ref)

            def remove_row():
                if row_ref in self.adjust_hotkey_rows:
                    self.adjust_hotkey_rows.remove(row_ref)
                row_widget.setParent(None)
                row_widget.deleteLater()

            delete_btn.clicked.connect(remove_row)

        for rule in adjust_hotkeys_settings:
            if isinstance(rule, dict):
                add_adjust_hotkey_row(rule)

        btn_add_adjust_hotkey = PushButton("新建可调快捷键", card4)
        self.adjust_hotkey_add_button = btn_add_adjust_hotkey
        btn_add_adjust_hotkey.clicked.connect(lambda: add_adjust_hotkey_row())
        c4_lay.addWidget(btn_add_adjust_hotkey)
            
        # 「快捷键松手后生效（倒计时）」的开关与时长滑杆不在这里 —— 它们在
        # **「软件设置」**卡片里，位置对齐 macOS 版 ToolsView 的同一段。

        btn_save_hotkeys = PrimaryPushButton(FIF.TAG, "保存并应用全局快捷键", card4)
        c4_lay.addWidget(btn_save_hotkeys)
        
        def save_and_apply_hotkeys():
            new_hotkeys = {}
            for act_name, (m_combo, k_combo) in self.hotkey_combos.items():
                m_val = m_combo.currentText()
                k_val = k_combo.currentText()
                new_hotkeys[act_name] = {"modifier": m_val, "key": k_val}

            new_adjust_hotkeys = []
            for row in self.adjust_hotkey_rows:
                if not row["widget"].parent():
                    continue
                param_idx = row["param"].currentIndex()
                param_key = param_keys[param_idx] if 0 <= param_idx < len(param_keys) else "backlight"
                cfg = ADJUSTABLE_HOTKEY_PARAMS[param_key]
                try:
                    step_val = abs(int(row["step"].text().strip()))
                except Exception:
                    step_val = cfg.get("step", 1)
                if step_val <= 0:
                    step_val = cfg.get("step", 1)
                new_adjust_hotkeys.append({
                    "param": param_key,
                    "direction": "decrease" if row["direction"].currentText() == "减少" else "increase",
                    "step": step_val,
                    "modifier": row["modifier"].currentText(),
                    "key": row["key"].currentText(),
                })
                
            update_settings({
                "hotkeys": new_hotkeys,
                "adjust_hotkeys": new_adjust_hotkeys,
            })
            
            self.register_global_hotkeys()
            self.log("全局快捷键保存并重新注册成功！")
            
            self.tray_icon.showMessage(
                "红米 G Pro 27U Toolbox",
                "全局快捷键已保存并重新应用！",
                QSystemTrayIcon.MessageIcon.Information,
                2000
            )
            
        btn_save_hotkeys.clicked.connect(save_and_apply_hotkeys)
        grid.addWidget(card4, 3, 0, 1, 2)

        layout.addLayout(grid)

        # 软件更新与关于
        update_card = SimpleCardWidget(container)
        uc_lay = QVBoxLayout(update_card)
        uc_lay.setContentsMargins(20, 18, 20, 18)
        uc_lay.setSpacing(10)
        self._add_icon_title(uc_lay, FIF.UPDATE, "软件更新与关于", update_card)

        app_ver = get_app_version()
        ver_display = f"v{app_ver}" if parse_semver(app_ver) is not None else f"开发版本 ({app_ver})"
        self.lbl_app_version = BodyLabel(f"当前版本：{ver_display}", update_card)
        uc_lay.addWidget(self.lbl_app_version)

        self.chk_auto_check_updates = CheckBox("启动时自动检查更新（每天最多一次）", update_card)
        self.chk_auto_check_updates.setChecked(bool(load_settings().get("auto_check_updates", True)))
        self.chk_auto_check_updates.stateChanged.connect(
            lambda state: update_settings({"auto_check_updates": bool(state)})
        )
        uc_lay.addWidget(self.chk_auto_check_updates)

        self.update_status_label = CaptionLabel("检查 Windows 端是否有新的正式版本发布。", update_card)
        self.update_status_label.setWordWrap(True)
        uc_lay.addWidget(self.update_status_label)

        update_btn_row = QHBoxLayout()
        update_btn_row.setSpacing(10)
        self.btn_check_updates = PushButton(FIF.SYNC, "检查更新", update_card)
        self.btn_check_updates.clicked.connect(lambda: self.check_for_updates(manual=True))
        update_btn_row.addWidget(self.btn_check_updates)

        self.btn_view_update = PrimaryPushButton("查看更新内容", update_card)
        self.btn_view_update.setVisible(False)
        self.btn_view_update.clicked.connect(lambda: self.show_update_details_dialog())
        update_btn_row.addWidget(self.btn_view_update)

        self.btn_skip_update = PushButton("跳过此版本", update_card)
        self.btn_skip_update.setVisible(False)
        self.btn_skip_update.clicked.connect(lambda: self.skip_available_update())
        update_btn_row.addWidget(self.btn_skip_update)

        self.btn_open_releases = PushButton("打开 Releases 页面", update_card)
        self.btn_open_releases.clicked.connect(
            lambda: QDesktopServices.openUrl(QUrl(RELEASES_PAGE_URL))
        )
        update_btn_row.addWidget(self.btn_open_releases)
        update_btn_row.addStretch()
        uc_lay.addLayout(update_btn_row)
        layout.addWidget(update_card)

        github_link = BodyLabel(container)
        github_link.setText('仓库地址：<a href="https://github.com/YiHoooong/Mimonitor_Toolbox" style="color: #734EFF;">https://github.com/YiHoooong/Mimonitor_Toolbox</a>')
        github_link.setOpenExternalLinks(True)
        github_link.setAlignment(Qt.AlignmentFlag.AlignCenter)

        layout.addWidget(github_link)

        scroll.setWidget(container)
        return scroll

    def _sync_countdown_enabled_ui(self, enabled):
        """倒计时开关的联动：时长那一行跟着启用 / 置灰。

        对齐 macOS 版 ``ToolsView`` 的 ``.disabled(...)`` + ``.opacity(0.4)``。
        这里不配说明文案 —— 开关本身已经说明了状态。
        """
        row = getattr(self, "countdown_seconds_row", None)
        if row is None:
            return
        enabled = bool(enabled)
        row.setEnabled(enabled)
        # 整行降到 40% 透明（同 TraySliderRow 断连时的做法）
        if enabled:
            self._countdown_seconds_dim = None
            row.setGraphicsEffect(None)
        else:
            self._countdown_seconds_dim = QGraphicsOpacityEffect(row)
            self._countdown_seconds_dim.setOpacity(COUNTDOWN_DISABLED_OPACITY)
            row.setGraphicsEffect(self._countdown_seconds_dim)

    def _make_remote_page(self):
        container = QWidget()
        container.setObjectName("RemoteContainer")
        container.setStyleSheet("#RemoteContainer { background: transparent; }")
        layout = QVBoxLayout(container)
        layout.setContentsMargins(40, 30, 40, 30)
        layout.setSpacing(20)
        layout.setAlignment(Qt.AlignmentFlag.AlignTop)



        title = SubtitleLabel("遥控器", container)

        layout.addWidget(title)

        main_frame = QFrame(container)
        main_frame.setStyleSheet("background: transparent;")
        main_layout = QHBoxLayout(main_frame)
        main_layout.setContentsMargins(0, 0, 0, 0)
        main_layout.setSpacing(40)

        # High-End Remote Controller body (Simulated Hardware)
        remote_card = SimpleCardWidget(main_frame)
        remote_card.setFixedSize(300, 520)
        
        rc_layout = QVBoxLayout(remote_card)
        rc_layout.setContentsMargins(25, 25, 25, 25)
        rc_layout.setSpacing(18)
        rc_layout.setAlignment(Qt.AlignmentFlag.AlignTop)

        # Branding top
        logo_label = BodyLabel("G PRO CONTROL", remote_card)
        logo_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        logo_label.setStyleSheet("""
            font-size: 11px;
            font-weight: bold;
            letter-spacing: 3px;
            color: #0078d4;
            margin-bottom: 5px;
        """)
        rc_layout.addWidget(logo_label)

        # Top row: Power Button
        row_top = QHBoxLayout()
        row_top.setAlignment(Qt.AlignmentFlag.AlignCenter)
        power_btn = PushButton("⏻", remote_card)
        power_btn.setFixedSize(44, 44)
        power_btn.setStyleSheet("""
            QPushButton {
                background-color: #e81123;
                border: 1px solid #ff4350;
                border-radius: 22px;
                color: white;
                font-size: 18px;
                font-weight: bold;
            }
            QPushButton:hover {
                background-color: #ff2d3d;
                border-color: #ff5f6d;
            }
            QPushButton:pressed {
                background-color: #b30b18;
            }
        """)
        power_btn.clicked.connect(lambda: self._key("KEYCODE_POWER"))
        row_top.addWidget(power_btn)
        rc_layout.addLayout(row_top)

        # Menu buttons row (Home, Menu, Back)
        row_menu = QHBoxLayout()
        row_menu.setSpacing(10)
        
        btn_home = PushButton("主页", remote_card)
        btn_menu = PushButton("菜单", remote_card)
        btn_back = PushButton("返回", remote_card)

        for btn, key in [(btn_home, "KEYCODE_HOME"), (btn_menu, "KEYCODE_MENU"), (btn_back, "KEYCODE_BACK")]:
            btn.setFixedSize(72, 32)
            
            btn.clicked.connect(lambda checked=False, k=key: self._key(k))
            row_menu.addWidget(btn)
            
        rc_layout.addLayout(row_menu)

        # Elegant Circular D-Pad Wheel
        dpad_container = QFrame(remote_card)
        dpad_container.setFixedSize(190, 190)
        dpad_container.setStyleSheet("""
            QFrame {
                background-color: rgba(128, 128, 128, 0.1);
                border: 1px solid rgba(128, 128, 128, 0.2);
                border-radius: 95px;
            }
        """)
        dpad_layout = QGridLayout(dpad_container)
        dpad_layout.setContentsMargins(5, 5, 5, 5)
        dpad_layout.setSpacing(0)

        btn_up = PushButton("▲", dpad_container)
        btn_down = PushButton("▼", dpad_container)
        btn_left = PushButton("◀", dpad_container)
        btn_right = PushButton("▶", dpad_container)
        btn_ok = PrimaryPushButton("OK", dpad_container)

        btn_up.setFixedSize(50, 42)
        btn_down.setFixedSize(50, 42)
        btn_left.setFixedSize(42, 50)
        btn_right.setFixedSize(42, 50)
        btn_ok.setFixedSize(62, 62)

        # Style the D-pad arrow keys
        arrow_style = """
            QPushButton {
                background: transparent;
                border: none;
                color: #888888;
                font-size: 18px;
            }
            QPushButton:hover {
                color: #0078d4;
            }
            QPushButton:pressed {
                color: #005a9e;
            }
        """
        for b in [btn_up, btn_down, btn_left, btn_right]:
            b.setStyleSheet(arrow_style)

        # Style the central circular OK button
        btn_ok.setStyleSheet("""
            QPushButton {
                background-color: #0078d4;
                border: 1px solid #0078d4;
                border-radius: 31px;
                color: white;
                font-weight: bold;
                font-size: 14px;
            }
            QPushButton:hover {
                background-color: #0086f0;
                border-color: #0086f0;
            }
            QPushButton:pressed {
                background-color: #006cc0;
            }
        """)

        btn_up.clicked.connect(lambda: self._key("KEYCODE_DPAD_UP"))
        btn_down.clicked.connect(lambda: self._key("KEYCODE_DPAD_DOWN"))
        btn_left.clicked.connect(lambda: self._key("KEYCODE_DPAD_LEFT"))
        btn_right.clicked.connect(lambda: self._key("KEYCODE_DPAD_RIGHT"))
        btn_ok.clicked.connect(lambda: self._key("KEYCODE_DPAD_CENTER"))

        dpad_layout.addWidget(btn_up, 0, 1, Qt.AlignmentFlag.AlignCenter)
        dpad_layout.addWidget(btn_left, 1, 0, Qt.AlignmentFlag.AlignCenter)
        dpad_layout.addWidget(btn_ok, 1, 1, Qt.AlignmentFlag.AlignCenter)
        dpad_layout.addWidget(btn_right, 1, 2, Qt.AlignmentFlag.AlignCenter)
        dpad_layout.addWidget(btn_down, 2, 1, Qt.AlignmentFlag.AlignCenter)

        # Add D-pad wrapper with alignment to layout
        dpad_wrapper = QHBoxLayout()
        dpad_wrapper.setAlignment(Qt.AlignmentFlag.AlignCenter)
        dpad_wrapper.addWidget(dpad_container)
        rc_layout.addLayout(dpad_wrapper)

        # Vol Row: Pill layout (Vol-, Mute, Vol+)
        vol_layout = QHBoxLayout()
        vol_layout.setSpacing(8)
        vol_layout.setAlignment(Qt.AlignmentFlag.AlignCenter)

        btn_vol_down = PushButton("🔉 音量-", remote_card)
        btn_mute = PushButton("🔇 静音", remote_card)
        btn_vol_up = PushButton("🔊 音量+", remote_card)

        for btn, key in [(btn_vol_down, "KEYCODE_VOLUME_DOWN"), (btn_mute, "KEYCODE_VOLUME_MUTE"), (btn_vol_up, "KEYCODE_VOLUME_UP")]:
            btn.setFixedSize(74, 34)
            
            btn.clicked.connect(lambda checked=False, k=key: self._key(k))
            vol_layout.addWidget(btn)

        rc_layout.addLayout(vol_layout)
        main_layout.addWidget(remote_card, 0, Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(main_frame)
        return container

    def _add_slider(self, parent_layout, title, name, lo, hi, default, jni_key=None, settings_keys=None, visual_lo=None):
        card = SimpleCardWidget(self)
        layout = QHBoxLayout(card)
        layout.setContentsMargins(15, 10, 15, 10)

        name_label = BodyLabel(title, card)
        name_label.setFixedWidth(100)
        layout.addWidget(name_label)

        slider = PageScrollSlider(Qt.Orientation.Horizontal, card)
        slider.setRange(lo, hi)
        slider.setValue(default)
        if visual_lo is not None:
            slider.setVisualMinimum(visual_lo)
        layout.addWidget(slider)

        val_label = BodyLabel(str(default), card)
        val_label.setFixedWidth(40)
        val_label.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        layout.addWidget(val_label)

        slider.valueChanged.connect(lambda v: val_label.setText(str(v)))
        self.sliders[name] = (slider, val_label)

        _debounce_timer = QTimer(card)
        _debounce_timer.setSingleShot(True)
        _debounce_timer.setInterval(300)

        def on_commit():
            if not self.check_connection():
                return
            v = slider.value()
            self._mark_adb_busy(2.5)
            def operation():
                with self.adb.transaction():
                    if jni_key:
                        self.adb.jni_set(jni_key, v, check=True)
                        self.adb.refresh_pq(check=True)
                    if settings_keys:
                        for k in settings_keys: self.adb.put(k, str(v), check=True)
            def success():
                self.log(f"{title}: {v}")
                self._note_picture_change()

            self._run_adb_action(
                title,
                operation,
                success,
                lambda: self._force_refresh_page("picturePage"),
            )

        _debounce_timer.timeout.connect(on_commit)
        slider.valueChanged.connect(lambda v: _debounce_timer.start())
        self._register_slider_debounce_timer(name, _debounce_timer)
        parent_layout.addWidget(card)

    def _register_slider_debounce_timer(self, name, timer):
        timers = getattr(self, "_slider_debounce_timers", None)
        if timers is None:
            timers = {}
            self._slider_debounce_timers = timers
        timers[name] = timer

    def _add_color_gain_slider(self, parent_layout, title, name, settings_key, jni_key):
        card = SimpleCardWidget(self)
        layout = QHBoxLayout(card)
        layout.setContentsMargins(15, 10, 15, 10)

        name_label = BodyLabel(title, card)
        name_label.setFixedWidth(100)
        layout.addWidget(name_label)

        slider = PageScrollSlider(Qt.Orientation.Horizontal, card)
        slider.setRange(524, 1524)
        slider.setValue(1024)
        layout.addWidget(slider)

        val_label = BodyLabel("1024", card)
        val_label.setFixedWidth(48)
        val_label.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        layout.addWidget(val_label)

        slider.valueChanged.connect(lambda v: val_label.setText(str(v)))
        self.sliders[name] = (slider, val_label)

        _debounce_timer = QTimer(card)
        _debounce_timer.setSingleShot(True)
        _debounce_timer.setInterval(300)

        def on_commit():
            self._set_color_gain(title, settings_key, jni_key, slider.value())

        _debounce_timer.timeout.connect(on_commit)
        slider.valueChanged.connect(lambda _v: _debounce_timer.start())
        self._register_slider_debounce_timer(name, _debounce_timer)
        parent_layout.addWidget(card)
        self.color_gain_cards.append(card)
        card.setVisible(False)

    def _add_light_slider(self, parent_layout, title, name, lo, hi, default):
        card = SimpleCardWidget(self)
        layout = QHBoxLayout(card)
        layout.setContentsMargins(15, 10, 15, 10)

        name_label = BodyLabel(title, card)
        name_label.setFixedWidth(100)
        layout.addWidget(name_label)

        slider = PageScrollSlider(Qt.Orientation.Horizontal, card)
        slider.setRange(lo, hi)
        slider.setValue(default)
        layout.addWidget(slider)

        val_label = BodyLabel(str(default), card)
        val_label.setFixedWidth(40)
        val_label.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        layout.addWidget(val_label)

        slider.valueChanged.connect(lambda v: val_label.setText(str(v)))
        self.sliders[name] = (slider, val_label)

        _debounce_timer = QTimer(card)
        _debounce_timer.setSingleShot(True)
        _debounce_timer.setInterval(300)
        _debounce_timer.timeout.connect(lambda: self._set_screen_light_illumination(slider.value()))
        slider.valueChanged.connect(lambda v: _debounce_timer.start())
        self._register_slider_debounce_timer(name, _debounce_timer)
        parent_layout.addWidget(card)

    def _btn_section(self, parent_layout, title, buttons, state_key=None, hint=None, right_widget=None):
        card = SimpleCardWidget(self)
        if hint:
            outer = QVBoxLayout(card)
            outer.setContentsMargins(15, 10, 15, 10)
            outer.setSpacing(6)
            layout = QHBoxLayout()
            layout.setContentsMargins(0, 0, 0, 0)
            outer.addLayout(layout)
            hint_lbl = CaptionLabel(hint, card)
            hint_lbl.setWordWrap(True)
            outer.addWidget(hint_lbl)
        else:
            layout = QHBoxLayout(card)
            layout.setContentsMargins(15, 10, 15, 10)
        
        title_label = BodyLabel(title, card)
        title_label.setFixedWidth(180)
        layout.addWidget(title_label)
        
        btns_layout = QHBoxLayout()
        btns_layout.setSpacing(8)
        btns_layout.setAlignment(Qt.AlignmentFlag.AlignLeft)
        
        if state_key:
            if state_key not in self.state_buttons:
                self.state_buttons[state_key] = {}
            for text, val, cmd in buttons:
                b = ToggleButton(text, card)
                b.setCheckable(True)
                b.setMinimumWidth(80)
                b.clicked.connect(cmd)
                btns_layout.addWidget(b)
                self.state_buttons[state_key][val] = b
        else:
            for text, cmd in buttons:
                b = PushButton(text, card)
                b.setMinimumWidth(80)
                b.clicked.connect(cmd)
                btns_layout.addWidget(b)
                
        layout.addLayout(btns_layout)
        if right_widget is not None:
            layout.addStretch(1)
            layout.addWidget(right_widget)
        parent_layout.addWidget(card)
        return card

    def _add_icon_title(self, layout, icon, text, parent):
        row = QHBoxLayout()
        row.setSpacing(9)
        row.setContentsMargins(0, 0, 0, 0)
        row.setAlignment(Qt.AlignmentFlag.AlignVCenter)
        icon_widget = IconWidget(icon, parent)
        icon_widget.setFixedSize(18, 18)
        row.addWidget(icon_widget, 0, Qt.AlignmentFlag.AlignVCenter)
        label = SubtitleLabel(text, parent)
        label.setFixedHeight(26)
        row.addWidget(label, 0, Qt.AlignmentFlag.AlignVCenter)
        row.addStretch(1)
        wrapper = QWidget(parent)
        wrapper.setFixedHeight(26)
        wrapper.setLayout(row)
        layout.addWidget(wrapper)
        return label
