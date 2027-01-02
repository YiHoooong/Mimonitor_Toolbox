"""主窗口状态、托盘、原生消息和应用生命周期。"""

import ctypes
import os
import subprocess
import sys
import threading
import time

from PyQt6 import sip
from PyQt6.QtCore import QTimer, QUrl, Qt, pyqtSignal
from PyQt6.QtGui import QColor, QCursor, QDesktopServices, QIcon, QPainter, QPixmap
from PyQt6.QtWidgets import (
    QApplication,
    QFileDialog,
    QSystemTrayIcon,
)
from qfluentwidgets import (
    Action,
    FluentIcon as FIF,
    FluentWindow,
    MenuAnimationType,
    MenuIndicatorType,
    MessageBox,
    PushButton,
    qconfig,
)

from . import adb as adb_runtime
from .adb import (
    adb_run,
    adb_text_has_disconnected_marker,
    block_adb_spawns,
    cleanup_adb_processes,
    drain_startup_warnings,
    is_connected_status_text,
    normalize_status_text,
    set_async_error_handler,
    unblock_adb_spawns,
)
from .core import (
    ADJUSTABLE_HOTKEY_PARAMS,
    HOTKEY_EXTRA_VK,
    SOUND_OUTPUT_SETTINGS_KEY,
    get_log_dir,
    load_settings,
    update_settings,
)
from .device_features import DeviceFeaturesMixin
from .display_features import DisplayFeaturesMixin
from .pages import PagesMixin
from .presets import BASELINE_PRESET_ID, tray_presets_for_menu
from .updater import (
    RELEASES_PAGE_URL,
    evaluate_update,
    fetch_update_manifest,
    get_app_version,
    parse_semver,
    should_auto_check,
)
from .widgets import (
    CloseConfirmDialog,
    OsdHud,
    CurrentPresetBanner,
    PresetEditMergedNoticeDialog,
    TrayMenu,
    TrayOptionMenu,
    TraySliderCard,
    sync_system_theme,
)
from .windows import (
    MOD_ALT,
    MOD_CONTROL,
    MOD_SHIFT,
    MOD_WIN,
    WM_DISPLAYCHANGE,
    WM_ENDSESSION,
    WM_HOTKEY,
    WM_QUERYENDSESSION,
    WM_SETTINGCHANGE,
    autostart_needs_repair,
    dispatch_power_broadcast,
    get_autostart_path,
    get_executable_path,
    install_autostart,
    remove_autostart,
    user32,
)


_log_file_lock = threading.RLock()


def _safe_delete_later(widget):
    """在 Qt C++ 对象仍存活（或测试替身）时安全排程 deleteLater。"""
    if not isinstance(widget, sip.simplewrapper) or not sip.isdeleted(widget):
        widget.deleteLater()


def _is_immersive_color_set_lparam(lparam):
    """判断 WM_SETTINGCHANGE 的 lParam 是否指向 ImmersiveColorSet。"""
    if not lparam:
        return False
    try:
        return ctypes.wstring_at(lparam) == "ImmersiveColorSet"
    except Exception:
        return False


def _window_title_base():
    ver = get_app_version()
    if parse_semver(ver) is not None:
        return f"红米 G Pro 27U Toolbox v{ver}"
    return f"红米 G Pro 27U Toolbox {ver}"


def _write_log_line(app_obj, text, ui_visible=True):
    """输出一行日志到控件（可选）与本地日志文件（开启时始终写入）。"""
    if ui_visible:
        if hasattr(app_obj.log_widget, "appendPlainText"):
            app_obj.log_widget.appendPlainText(text)
        else:
            app_obj.log_widget.append(text)
        scroll_bar = app_obj.log_widget.verticalScrollBar()
        scroll_bar.setValue(scroll_bar.maximum())
    with _log_file_lock:
        if adb_runtime._log_file and adb_runtime._log_to_file_enabled:
            try:
                adb_runtime._log_file.write(text + "\n")
                adb_runtime._log_file.flush()
            except Exception:
                pass


class App(PagesMixin, DisplayFeaturesMixin, DeviceFeaturesMixin, FluentWindow):
    # Signals for thread-safe UI updates
    log_signal = pyqtSignal(str)
    detail_log_signal = pyqtSignal(str)
    status_signal = pyqtSignal(str)
    values_signal = pyqtSignal(dict)
    jni_values_signal = pyqtSignal(dict)
    devices_signal = pyqtSignal(int, list)
    scan_finished_signal = pyqtSignal(int, str, list, str)
    message_signal = pyqtSignal(str, str, str) # type, title, text
    apk_install_finished = pyqtSignal(bool, str, str)
    guardian_status_signal = pyqtSignal(dict)
    guardian_migration_prompt_signal = pyqtSignal()
    auto_scan_signal = pyqtSignal()
    page_refresh_finished = pyqtSignal(str, bool)
    adb_action_finished = pyqtSignal(object, bool, str)
    adb_server_event = pyqtSignal(str, str)
    resume_reconnect_finished = pyqtSignal(int, int, bool, str)
    connection_recovery_requested = pyqtSignal(int, str, str)
    reconnect_target_probe_finished = pyqtSignal(int, bool)
    resume_discovery_finished = pyqtSignal(int, list, str)
    daemon_event_signal = pyqtSignal(str, str, str)
    update_check_finished = pyqtSignal(bool, object, str)

    def __init__(self):
        super().__init__()
        QApplication.setQuitOnLastWindowClosed(False)
        self.initialize_device_features()
        self.mode_btns = {}
        self.sliders = {}
        self.state_buttons = {}
        self.color_gain_cards = []

        # 初始化日志文件路径（等用户开启时再创建文件）
        adb_runtime._log_path = os.path.join(get_log_dir(), f"log_{time.strftime('%Y%m%d_%H%M%S')}.txt")
        self.is_forcing_exit = False
        self.adb_connected = False
        self._cleanup_done = False
        self._windows_session_ending = False
        self._scan_id = 0
        self._scan_running = False
        self._scan_cancel_event = None
        self._connection_in_progress = False
        self._available_update = None
        self._update_banner_dismissed = False
        self._update_check_in_progress = False

        # Window properties
        self.setWindowTitle(_window_title_base())
        # 自动任务卡片一行（原尺寸控件 + 启用开关 + 选项按钮）实测约 926px；
        # 默认收起侧栏时 1100 宽约剩 991px 可放下。展开侧栏会更紧，属小窗口的取舍。
        self.setMinimumSize(1100, 700)
        self.resize(1100, 740)
        # qfluentwidgets 默认窗口宽 ≥1008 就把侧栏自动展开(322px)挤占内容；
        # 旧版 1000 宽在阈值下所以侧栏不挤。抬高阈值禁用自动展开，恢复旧版观感。
        self.navigationInterface.panel.setMinimumExpandWidth(1 << 30)

        # Connect signals
        self.log_signal.connect(self._on_log)
        self.detail_log_signal.connect(self._on_detail_log)
        self.status_signal.connect(self._on_status)
        self.values_signal.connect(self._apply_polled_values)
        self.jni_values_signal.connect(self._apply_polled_jni_values)
        self.devices_signal.connect(self._update_scanned_devices)
        self.scan_finished_signal.connect(self._finish_scan)
        self.message_signal.connect(self._show_message_box)
        self.apk_install_finished.connect(self._on_apk_install_finished)
        self.guardian_status_signal.connect(self._apply_guardian_status)
        self.guardian_migration_prompt_signal.connect(self._prompt_guardian_migration)
        self.auto_scan_signal.connect(lambda: self.scan_net(auto=True))
        self.page_refresh_finished.connect(self._finish_page_refresh)
        self.adb_action_finished.connect(self._finish_adb_action)
        self.adb_server_event.connect(self._on_adb_server_event)
        self.resume_reconnect_finished.connect(self._finish_resume_reconnect_attempt)
        self.connection_recovery_requested.connect(self._handle_connection_recovery_request)
        self.reconnect_target_probe_finished.connect(self._finish_reconnect_target_probe)
        self.resume_discovery_finished.connect(self._finish_resume_discovery)
        self.daemon_event_signal.connect(self._on_daemon_watch_event)
        self.update_check_finished.connect(self._on_update_check_finished)
        set_async_error_handler(self._report_background_error)

        # Setup layout and components
        self.osd = OsdHud(self)
        self.setup_ui()
        self._sync_autostart()
        self.setup_tray()
        self.initialize_display_features()
        for warning in drain_startup_warnings():
            self.log_signal.emit(warning)
        self.register_global_hotkeys()

        # 页面切换时按需加载数据
        self.stackedWidget.currentChanged.connect(self._on_page_changed)
        self.adb_keepalive_timer = QTimer(self)
        self.adb_keepalive_timer.setInterval(15000)
        self.adb_keepalive_timer.timeout.connect(self._keep_adb_alive)
        self.adb_keepalive_timer.start()
        self.adb_server_monitor_timer = QTimer(self)
        self.adb_server_monitor_timer.setInterval(1000)
        self.adb_server_monitor_timer.timeout.connect(self._monitor_adb_server)
        self.adb_server_monitor_timer.start()
        self.hdr_memory_timer = QTimer(self)
        self.hdr_memory_timer.setInterval(3000)
        self.hdr_memory_timer.timeout.connect(lambda: self._poll_hdr_memory_state("timer"))
        self.hdr_memory_timer.start()
        self._daemon_watch_debounce_timer = QTimer(self)
        self._daemon_watch_debounce_timer.setSingleShot(True)
        self._daemon_watch_debounce_timer.setInterval(300)
        self._daemon_watch_debounce_timer.timeout.connect(self._flush_watched_page_refreshes)
        self.initialize_preset_features()
        if sys.platform == 'win32':
            from .program320_controller import Program320Controller
            self._program320_controller = Program320Controller(self)
        self._preset_sync()
        # 顶部指示条：显示当前使用的预设（无按钮）
        self._preset_banner = CurrentPresetBanner(self)
        self._preset_notice_shown_this_session = False
        QTimer.singleShot(0, self._update_preset_banner)
        QTimer.singleShot(0, self._update_hdr_memory_status_label)
        QTimer.singleShot(0, self._update_freesync_memory_status_label)
        QTimer.singleShot(900, self._auto_connect_on_startup)
        QTimer.singleShot(4500, self._maybe_auto_check_updates)
        qconfig.themeChangedFinished.connect(self._refresh_theme_sensitive_widgets)
        app_inst = QApplication.instance()
        style_hints = app_inst.styleHints() if app_inst is not None and hasattr(app_inst, "styleHints") else None
        if style_hints is not None and hasattr(style_hints, "colorSchemeChanged"):
            style_hints.colorSchemeChanged.connect(self._on_system_theme_event)
        self._style_hints_ref = style_hints
        QApplication.instance().aboutToQuit.connect(self.cleanup_before_exit)

    def setup_tray(self):
        self.tray_icon = QSystemTrayIcon(self)

        # Create a beautiful, crisp G Pro theme icon dynamically!
        pixmap = QPixmap(32, 32)
        pixmap.fill(Qt.GlobalColor.transparent)
        painter = QPainter(pixmap)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setBrush(QColor("#734EFF"))
        painter.setPen(Qt.PenStyle.NoPen)
        painter.drawEllipse(2, 2, 28, 28)
        painter.setPen(QColor("white"))
        font = painter.font()
        font.setBold(True)
        font.setPixelSize(18)
        painter.setFont(font)
        painter.drawText(pixmap.rect(), Qt.AlignmentFlag.AlignCenter, "G")
        painter.end()
        icon = QIcon(pixmap)

        self.tray_icon.setIcon(icon)
        self.setWindowIcon(icon)
        self.tray_icon.setToolTip("红米 G Pro 27U Toolbox")

        # 不调用 setContextMenu：那样右键会被 Qt 直接接管、activated 收不到
        # Context，也无法在每次弹出前重建菜单（打勾需要反映最新值）。
        self.tray_icon.activated.connect(self.on_tray_activated)
        self.tray_icon.show()

    def _tray_item_ids(self):
        ids = load_settings().get("tray_items", [])
        if not isinstance(ids, list):
            return []
        return [str(i) for i in ids]

    def _tray_presets_for_menu(self):
        settings = load_settings()
        return tray_presets_for_menu(
            settings.get("tray_presets"),
            settings.get("presets"),
        )

    def tray_apply_preset(self, preset_id):
        """从托盘菜单切换预设或退回无预设。"""
        active_id = self.active_preset_id() if hasattr(self, "active_preset_id") else None
        current_id = active_id or BASELINE_PRESET_ID
        if preset_id == current_id:
            return
        if preset_id == BASELINE_PRESET_ID:
            self._preset_restore_baseline()
        else:
            self._preset_apply(preset_id)

    def _tray_submenu_icon(self, entry_id):
        candidates = {
            "picture_mode": "VIEW", "local_dimming": "TILES",
            "color_space": "PALETTE", "color_temp": "CONSTRACT",
            "response_time": "SPEED_MEDIUM", "memc": "VIDEO", "freesync": "SYNC",
            "crosshair": "ADD", "dynamic_crosshair": "GAME",
            "sniper_scope": "ZOOM_IN", "sniper_scope_night": "QUIET_HOURS",
            "mode_320": "SPEED_HIGH", "fps_counter": "MARKET",
            "stopwatch": "STOP_WATCH", "game_timer": "RINGER",
            "input_source": "LINK", "sound_output": "SPEAKERS", "volume": "VOLUME", "backlight": "BRIGHTNESS",
            "black_level": "PHOTO", "contrast": "CONSTRACT",
            "saturation": "PALETTE", "hue": "PALETTE",
            "sharpness": "ZOOM", "red_gain": "PALETTE",
            "green_gain": "PALETTE", "blue_gain": "PALETTE",
            "atmosphere_illumination": "BRIGHTNESS",
        }
        name = candidates.get(entry_id)
        return getattr(FIF, name) if name else None

    def build_tray_menu(self):
        """构建 Fluent 风格托盘菜单。每次弹出前重建，保证打勾是当前值。"""
        menu = TrayMenu(parent=self)

        status_action = Action(self.status_label.text() or "未连接", menu)
        status_action.setEnabled(False)
        menu.addAction(status_action)
        if self._available_update is not None and not self._update_banner_dismissed:
            update_action = Action(
                FIF.UPDATE,
                f"发现新版本 v{self._available_update.version}",
                menu,
            )
            update_action.triggered.connect(self._open_update_from_tray)
            menu.addAction(update_action)
        menu.addSeparator()

        entries = {e["id"]: e for e in self.tray_entry_catalog()}
        configured = [i for i in self._tray_item_ids() if i in entries]
        preset_entries = self._tray_presets_for_menu()
        if not configured and not preset_entries:
            empty = Action("还没添加快捷项，去「工具与设置」里挑几个", menu)
            empty.setEnabled(False)
            menu.addAction(empty)
        if preset_entries:
            preset_menu = TrayOptionMenu(
                "预设模式", parent=menu, indicatorType=MenuIndicatorType.RADIO
            )
            active_id = self.active_preset_id() if hasattr(self, "active_preset_id") else None
            selected_id = active_id or BASELINE_PRESET_ID
            connected = bool(getattr(self, "adb_connected", False))
            has_snapshot = bool(
                hasattr(self, "has_preset_snapshot") and self.has_preset_snapshot()
            )
            preset_icon = FIF.PALETTE
            for preset in preset_entries:
                pid = preset["id"]
                act = Action(preset_icon, preset["name"], preset_menu)
                act.setCheckable(True)
                if connected and pid == selected_id:
                    act.setChecked(True)
                act.triggered.connect(
                    lambda _checked=False, target_id=pid: self.tray_apply_preset(target_id)
                )
                preset_menu.addAction(act)
            preset_menu.setIcon(preset_icon.icon())
            menu.addMenu(preset_menu)
            if configured:
                menu.addSeparator()
        for entry_id in configured:
            entry = entries[entry_id]
            current = self.tray_entry_value(entry_id)
            icon = self._tray_submenu_icon(entry_id)
            if entry["kind"] == "options":
                submenu = TrayOptionMenu(
                    entry["label"], parent=menu, indicatorType=MenuIndicatorType.RADIO
                )
                for value, name in entry["options"]:
                    act = Action(icon, name, submenu) if icon is not None else Action(name, submenu)
                    act.setCheckable(True)
                    if current is not None and int(current) == int(value):
                        act.setChecked(True)
                    act.triggered.connect(
                        lambda _checked=False, eid=entry_id, v=value: self.tray_apply_option(eid, v)
                    )
                    submenu.addAction(act)
                if icon is not None:
                    submenu.setIcon(icon.icon())
                menu.addMenu(submenu)
            else:
                # 数值条目：菜单行保留「标签   数值」，悬停弹出独立圆角浮条
                # （TraySliderCard）。数值就显示在这一行，拖动时实时同步。
                card = TraySliderCard(
                    icon,
                    entry["label"],
                    entry["min"],
                    entry["max"],
                    current if current is not None else entry["min"],
                    # 走 lambda 延迟查找 self.tray_set_value：直接传方法引用会在构造时
                    # 就绑死，测试里 patch 不掉（也拿不到后续替换）
                    on_change=lambda eid, value: self.tray_set_value(eid, value),
                    step=entry.get("step"),
                    entry_id=entry_id,
                    parent=menu,
                )
                card.set_connected(self.adb_connected)
                if icon is not None:
                    # addMenu 画的是 menu.icon()，不设的话这一行就没有图标，
                    # 和取值型行不一致
                    card.setIcon(icon.icon())
                menu.addMenu(card)
                # 行宽预留到取值范围内最长那一档，拖到 99→100 不会撑开菜单
                card.sync_row_text(card.value())

        menu.addSeparator()
        show_action = Action(FIF.HOME, "显示主窗口", menu)
        show_action.triggered.connect(self.show_and_raise)
        menu.addAction(show_action)
        exit_action = Action(FIF.POWER_BUTTON, "退出程序", menu)
        exit_action.triggered.connect(self.force_exit)
        menu.addAction(exit_action)
        return menu

    def popup_tray_menu(self):
        if getattr(self, "_cleanup_done", False) or getattr(self, "is_forcing_exit", False):
            return
        if getattr(self, "_tray_menu_open", False):
            active = getattr(self, "_tray_menu", None)
            if active is not None:
                active.close()
            return
        # 每次弹出都重建（打勾要反映最新值），旧的显式关闭并释放避免累积
        previous = getattr(self, "_tray_menu", None)
        if previous is not None:
            previous.close()
            previous.deleteLater()
        menu = self.build_tray_menu()
        self._tray_menu = menu
        self._tray_menu_open = True
        try:
            # ani=False 在库里其实没被使用，必须传 aniType=NONE 才真的不播放动画；
            # 子菜单同理，见 TrayOptionMenu / TraySliderCard
            menu.exec(QCursor.pos(), aniType=MenuAnimationType.NONE)
        finally:
            self._tray_menu_open = False

    def _check_adb_when_restored(self):
        if getattr(self, "_cleanup_done", False) or getattr(self, "is_forcing_exit", False):
            return
        if getattr(self, "adb_connected", False) and getattr(self.adb, "ip", ""):
            self._keep_adb_alive()

    def _restore_main_window(self):
        if getattr(self, "_cleanup_done", False) or getattr(self, "is_forcing_exit", False):
            return
        self._on_system_theme_event()
        state = self.windowState()
        self.setWindowState((state & ~Qt.WindowState.WindowMinimized) | Qt.WindowState.WindowActive)
        self.showNormal()
        self.raise_()
        self.activateWindow()

        if sys.platform == "win32" and user32:
            try:
                hwnd = int(self.winId())
                SW_RESTORE = 9
                HWND_TOPMOST = -1
                HWND_NOTOPMOST = -2
                SWP_NOSIZE = 0x0001
                SWP_NOMOVE = 0x0002
                SWP_SHOWWINDOW = 0x0040
                user32.ShowWindow(hwnd, SW_RESTORE)
                user32.BringWindowToTop(hwnd)
                user32.SetForegroundWindow(hwnd)
                flags = SWP_NOMOVE | SWP_NOSIZE | SWP_SHOWWINDOW
                user32.SetWindowPos(hwnd, HWND_TOPMOST, 0, 0, 0, 0, flags)
                user32.SetWindowPos(hwnd, HWND_NOTOPMOST, 0, 0, 0, 0, flags)
            except Exception:
                pass

    def show_and_raise(self):
        if getattr(self, "_cleanup_done", False) or getattr(self, "is_forcing_exit", False):
            return
        self._restore_main_window()
        QTimer.singleShot(0, self._restore_main_window)
        QTimer.singleShot(120, self._restore_main_window)
        QTimer.singleShot(250, self._check_adb_when_restored)


    def on_tray_activated(self, reason):
        if reason == QSystemTrayIcon.ActivationReason.Context:
            self.popup_tray_menu()
            return
        if reason == QSystemTrayIcon.ActivationReason.Trigger:
            is_minimized = bool(self.windowState() & Qt.WindowState.WindowMinimized)
            if self.isVisible() and not is_minimized:
                self.hide()
            else:
                self.show_and_raise()

    def register_global_hotkeys(self):
        if sys.platform != "win32" or not user32:
            return
            
        self.unregister_all_hotkeys()
        
        settings = load_settings()
        hotkeys = settings.get("hotkeys", {})
        adjust_hotkeys = settings.get("adjust_hotkeys", [])
        
        self.hotkey_registry = {}
        
        mod_map = {
            "无": 0,
            "Ctrl + Alt": MOD_CONTROL | MOD_ALT,
            "Ctrl + Shift": MOD_CONTROL | MOD_SHIFT,
            "Alt + Shift": MOD_ALT | MOD_SHIFT,
            "Win + Shift": MOD_WIN | MOD_SHIFT
        }
        
        vk_map = {}
        for i in range(1, 13):
            vk_map[f"F{i}"] = 0x6F + i
        for i in range(0, 10):
            vk_map[str(i)] = 0x30 + i
        for char in "ABCDEFGHIJKLMNOPQRSTUVWXYZ":
            vk_map[char] = ord(char)
        vk_map.update(HOTKEY_EXTRA_VK)
            
        hwnd = int(self.winId())
        
        hotkey_id = 1
        def register_one(payload, hk_conf):
            nonlocal hotkey_id
            mod_str = hk_conf.get("modifier", "无")
            key_str = hk_conf.get("key", "无")
            if mod_str == "无" and key_str == "无":
                return
                
            mod_val = mod_map.get(mod_str, 0)
            vk_val = vk_map.get(key_str, 0)
            if vk_val == 0:
                return
                
            res = user32.RegisterHotKey(hwnd, hotkey_id, mod_val, vk_val)
            if res:
                self.hotkey_registry[hotkey_id] = payload
                hotkey_id += 1
            else:
                label = payload.get("action") if isinstance(payload, dict) else str(payload)
                if isinstance(payload, dict) and payload.get("type") == "adjust":
                    cfg = ADJUSTABLE_HOTKEY_PARAMS.get(payload.get("rule", {}).get("param"), {})
                    label = cfg.get("label", "可调参数")
                self.log(f"快捷键注册失败或冲突: {label} ({mod_str} + {key_str})")

        for action_name, hk_conf in hotkeys.items():
            register_one({"type": "cycle", "action": action_name}, hk_conf)

        for rule in adjust_hotkeys:
            if isinstance(rule, dict):
                register_one({"type": "adjust", "rule": rule}, rule)

    def unregister_all_hotkeys(self):
        if sys.platform != "win32" or not user32 or not hasattr(self, "hotkey_registry"):
            return
        hwnd = int(self.winId())
        for hid in list(getattr(self, "hotkey_registry", {}).keys()):
            user32.UnregisterHotKey(hwnd, hid)
        self.hotkey_registry = {}

    def nativeEvent(self, eventType, message):
        if sys.platform == "win32" and eventType == b"windows_generic_MSG" and user32:
            msg = ctypes.wintypes.MSG.from_address(int(message))
            controller = vars(self).get('_program320_controller')
            if msg.message == WM_QUERYENDSESSION:
                self._windows_session_ending = True
                block_adb_spawns()
                if controller:
                    controller.suspend(True)
                return True, 1
            if msg.message == WM_ENDSESSION:
                if msg.wParam:
                    self._windows_session_ending = True
                    self.cleanup_before_exit()
                else:
                    self._windows_session_ending = False
                    unblock_adb_spawns()
                    if controller:
                        controller.suspend(False)
                return True, 0
            if msg.message == WM_HOTKEY:
                hotkey_id = msg.wParam
                if hotkey_id in getattr(self, "hotkey_registry", {}):
                    payload = self.hotkey_registry[hotkey_id]
                    if isinstance(payload, dict) and payload.get("type") == "adjust":
                        self.trigger_adjust_hotkey(payload.get("rule", {}))
                    else:
                        action = payload.get("action") if isinstance(payload, dict) else payload
                        self.trigger_hotkey_action(action)
                return True, 0
            if controller and msg.message == 0x0218 and msg.wParam in (4, 18):
                # WM_POWERBROADCAST: PBT_APMSUSPEND / PBT_APMRESUMEAUTOMATIC
                controller.suspend(msg.wParam == 4)
            if dispatch_power_broadcast(
                msg.message,
                msg.wParam,
                self._handle_windows_resume,
            ):
                return True, 1
            if msg.message == WM_DISPLAYCHANGE:
                self._schedule_hdr_memory_check("windows_event", delay_ms=600)
                if hasattr(self, "_schedule_display_change_refresh"):
                    self._schedule_display_change_refresh("WM_DISPLAYCHANGE", delay_ms=900)
            elif msg.message == WM_SETTINGCHANGE:
                self._schedule_hdr_memory_check("windows_event", delay_ms=600)
                if not msg.lParam or _is_immersive_color_set_lparam(msg.lParam):
                    self._on_system_theme_event()
        return super().nativeEvent(eventType, message)

    def _on_system_theme_event(self, *_args):
        """跟随系统时同步 Windows 深浅色；未触发主题切换时重申 Mica 避免反色。"""
        if getattr(self, "_cleanup_done", False) or sip.isdeleted(self):
            return
        if not sync_system_theme():
            if hasattr(self, "isMicaEffectEnabled") and self.isMicaEffectEnabled():
                self._onThemeChangedFinished()
            self.update()

    def _refresh_theme_sensitive_widgets(self):
        """主题切换完成后刷新自定义颜色的提示控件与框架区重绘。"""
        if getattr(self, "_cleanup_done", False) or sip.isdeleted(self):
            return
        if hasattr(self, "_update_game_mode_hint"):
            self._update_game_mode_hint()
        if hasattr(self, "_last_picture_mode_hint_value"):
            self._update_picture_mode_hint(self._last_picture_mode_hint_value)
        if hasattr(self, "navigationInterface"):
            self.navigationInterface.update()
        if hasattr(self, "titleBar"):
            self.titleBar.update()
        self.update()
















































    def cleanup_before_exit(self):
        controller = getattr(self, '_program320_controller', None)
        if controller:
            controller.shutdown()
        if getattr(self, "_cleanup_done", False):
            return
        self._cleanup_done = True
        try:
            qconfig.themeChangedFinished.disconnect(self._refresh_theme_sensitive_widgets)
        except Exception:
            pass
        try:
            style_hints = getattr(self, "_style_hints_ref", None)
            if style_hints is not None and hasattr(style_hints, "colorSchemeChanged"):
                style_hints.colorSchemeChanged.disconnect(self._on_system_theme_event)
        except Exception:
            pass
        set_async_error_handler(None)
        self._invalidate_connection_intent()
        self._cancel_resume_reconnect()
        self._cancel_scan("程序退出")
        session_ending = getattr(self, "_windows_session_ending", False)
        try:
            self.unregister_all_hotkeys()
        except Exception:
            pass
        try:
            DeviceFeaturesMixin._stop_source_polling(self)
            if hasattr(self, "adb_keepalive_timer"):
                self.adb_keepalive_timer.stop()
            if hasattr(self, "adb_server_monitor_timer"):
                self.adb_server_monitor_timer.stop()
            if hasattr(self, "_daemon_watch_debounce_timer"):
                self._daemon_watch_debounce_timer.stop()
            stop_watch = getattr(getattr(self, "adb", None), "stop_daemon_watch", None)
            if callable(stop_watch):
                stop_watch()
            for timer in getattr(self, "_slider_debounce_timers", {}).values():
                timer.stop()
        except Exception:
            pass
        try:
            if hasattr(self, "_auto_task_timer"):
                self._auto_task_timer.stop()
            if hasattr(self, "_preset_sync_timer"):
                self._preset_sync_timer.stop()
            banner = getattr(self, "_preset_banner", None)
            if banner is not None:
                banner.hide()
        except Exception:
            pass
        try:
            tray_menu = getattr(self, "_tray_menu", None)
            if tray_menu is not None:
                tray_menu.close()
                tray_menu.deleteLater()
                self._tray_menu = None
            osd = getattr(self, "osd", None)
            if osd is not None:
                if hasattr(osd, "shutdown"):
                    osd.shutdown()
                else:
                    osd.close()
                    osd.deleteLater()
                self.osd = None
        except Exception:
            pass
        try:
            if hasattr(self, "hdr_memory_timer"):
                self.hdr_memory_timer.stop()
            if hasattr(self, "_hdr_memory_apply_timer"):
                self._hdr_memory_apply_timer.stop()
            if hasattr(self, "_hdr_picture_refresh_timer"):
                self._hdr_picture_refresh_timer.stop()
            if hasattr(self, "_display_change_refresh_timer"):
                self._display_change_refresh_timer.stop()
        except Exception:
            pass
        if session_ending:
            block_adb_spawns()
            cleanup_adb_processes(kill_server=False)
        else:
            try:
                if getattr(self, "adb", None) and getattr(self.adb, "ip", ""):
                    adb_run(["disconnect", self.adb.serial], timeout=2)
            except Exception:
                pass
            block_adb_spawns()
            cleanup_adb_processes(kill_server=True)
        with _log_file_lock:
            try:
                if adb_runtime._log_file:
                    adb_runtime._log_file.flush()
                    adb_runtime._log_file.close()
            except Exception:
                pass
            finally:
                adb_runtime._log_file = None
                adb_runtime._log_to_file_enabled = False

    def force_exit(self):
        self.is_forcing_exit = True
        controller = getattr(self, '_program320_controller', None)
        if controller:
            self._auto_task_timer.stop()
            controller.request_quit(self._finish_program_exit)
            return
        App._finish_program_exit(self)

    def _finish_program_exit(self):
        tray = getattr(self, "tray_icon", None)
        if tray is not None:
            tray.hide()
        self.cleanup_before_exit()
        QApplication.quit()

    def _maybe_show_preset_edit_merged_notice(self):
        """进入预设页时弹出一次性更新提示；未勾「不再提示」则下次启动进预设页继续提示。"""
        if getattr(self, "_cleanup_done", False) or getattr(self, "_preset_notice_shown_this_session", False):
            return
        if load_settings().get("never_show_preset_edit_merged_notice", False):
            self._preset_notice_shown_this_session = True
            return
        if not self.isVisible():
            return
        self._preset_notice_shown_this_session = True
        dialog = PresetEditMergedNoticeDialog(self)
        try:
            accepted = dialog.exec()
            never_show = dialog.never_show_checked()
        finally:
            dialog.deleteLater()
        if accepted and never_show:
            update_settings({"never_show_preset_edit_merged_notice": True})

    def closeEvent(self, event):
        controller = getattr(self, '_program320_controller', None)
        if controller and controller.quit_callback and not controller.closed:
            event.ignore()
            return
        if getattr(self, "is_forcing_exit", False) or getattr(self, "_cleanup_done", False):
            self.cleanup_before_exit()
            event.accept()
            return
            
        settings = load_settings()
        if settings.get("never_ask_close", False):
            behavior = settings.get("close_behavior", "tray")
            if behavior == "tray":
                event.ignore()
                self.hide()
            elif controller:
                event.ignore()
                self.force_exit()
            else:
                self.tray_icon.hide()
                self.cleanup_before_exit()
                event.accept()
                QApplication.quit()
        else:
            dialog = CloseConfirmDialog(self)
            try:
                accepted = dialog.exec()
                choice = dialog.choice if accepted else None
                remember = dialog.chk_remember.isChecked() if accepted else False
            finally:
                dialog.deleteLater()
            if getattr(self, "is_forcing_exit", False) or getattr(self, "_cleanup_done", False):
                self.cleanup_before_exit()
                event.accept()
                return
            if accepted:
                update_settings({
                    "close_behavior": choice,
                    "never_ask_close": remember,
                })
                
                if choice == "tray":
                    event.ignore()
                    self.hide()
                    self.tray_icon.showMessage(
                        "红米 G Pro 27U Toolbox",
                        "程序已最小化到系统托盘。双击托盘图标可重新打开，您也可以在 [工具与设置] 页面更改设置。",
                        QSystemTrayIcon.MessageIcon.Information,
                        3000
                    )
                elif controller:
                    event.ignore()
                    self.force_exit()
                else:
                    self.tray_icon.hide()
                    self.cleanup_before_exit()
                    event.accept()
                    QApplication.quit()
            else:
                event.ignore()

    def is_verbose_log_enabled(self):
        toggle = getattr(self, "verbose_log_toggle", None)
        if toggle is not None:
            return bool(toggle.isChecked())
        return bool(load_settings().get("verbose_log", False))

    def _on_log(self, text):
        _write_log_line(self, text, ui_visible=True)

    def _on_detail_log(self, text):
        _write_log_line(self, text, ui_visible=self.is_verbose_log_enabled())

    def _toggle_verbose_log(self, state):
        enabled = state == Qt.CheckState.Checked.value or state == 2
        update_settings({"verbose_log": enabled})
        self.log(f"详细操作日志: {'开启' if enabled else '关闭（仅保留关键摘要）'}")

    def _report_background_error(self, error):
        self.log_signal.emit(
            f"后台任务异常: {type(error).__name__}: {error}"
        )

    def _toggle_log_file(self, state):
        enabled = (state == 2)
        with _log_file_lock:
            adb_runtime._log_to_file_enabled = enabled
            if adb_runtime._log_to_file_enabled and not adb_runtime._log_file:
                try:
                    os.makedirs(os.path.dirname(adb_runtime._log_path), exist_ok=True)
                    adb_runtime._log_file = open(adb_runtime._log_path, "a", encoding="utf-8")
                    adb_runtime._log_file.write(f"{'='*60}\n")
                    adb_runtime._log_file.write(f"红米 G Pro 27U Toolbox 日志 - {time.strftime('%Y-%m-%d %H:%M:%S')}\n")
                    adb_runtime._log_file.write(f"{'='*60}\n")
                    adb_runtime._log_file.flush()
                except OSError as e:
                    # 目录不可写（如安装到 Program Files）等情况：回退开关，不让异常冒泡到 Qt 槽
                    adb_runtime._log_to_file_enabled = False
                    adb_runtime._log_file = None
                    self.log_file_toggle.blockSignals(True)
                    self.log_file_toggle.setChecked(False)
                    self.log_file_toggle.blockSignals(False)
                    self.log(f"无法创建日志文件（目录不可写: {os.path.dirname(adb_runtime._log_path)}）: {e}")
                    return
        self.log(f"本地日志记录: {'开启' if adb_runtime._log_to_file_enabled else '关闭'}")

    def _toggle_autostart(self, state):
        enabled = (state == 2)
        ok = self._install_autostart() if enabled else self._remove_autostart()
        if ok:
            update_settings({"autostart": enabled})
            self.log("已设置开机自启动" if enabled else "已取消开机自启动")
            return
        chk = getattr(self, "chk_autostart", None)
        if chk is not None:
            chk.blockSignals(True)
            chk.setChecked(not enabled)
            chk.blockSignals(False)

    def _get_exe_path(self):
        return get_executable_path()

    def _sync_autostart(self):
        """设置里已开启自启动、但启动脚本失效时，按当前 exe 静默重写。"""
        if sys.platform != "win32":
            return
        if not load_settings().get("autostart", False):
            return
        if not autostart_needs_repair():
            return
        install_autostart(self._get_exe_path())

    def _install_autostart(self):
        ok = bool(install_autostart(self._get_exe_path()))
        if not ok:
            self.log("设置自启动失败")
        return ok

    def _remove_autostart(self):
        ok = bool(remove_autostart())
        if not ok:
            self.log("取消自启动失败")
        return ok

    def _toggle_4k_ui(self, state):
        enable = (state == 2)
        action = "启用" if enable else "关闭"
        target = "设置分辨率为 3840×2160、DPI 640" if enable else "恢复分辨率为 1920×1080、DPI 320"
        w = MessageBox(
            "需要重启显示器",
            f"{action} 4K UI 需要重启显示器才能生效。\n\n点击确定后将{target}，并重启显示器。\n\n是否继续？",
            self,
        )
        try:
            accepted = w.exec()
        finally:
            _safe_delete_later(w)
        if getattr(self, "_cleanup_done", False):
            return
        if not accepted:
            self.chk_4k.blockSignals(True)
            self.chk_4k.setChecked(not enable)
            self.chk_4k.blockSignals(False)
            return

        def operation():
            with self.adb.transaction():
                if enable:
                    self.adb.shell("wm size 3840x2160", check=True)
                    self.adb.shell("wm density 640", check=True)
                else:
                    self.adb.shell("wm size 1920x1080", check=True)
                    self.adb.shell("wm density 320", check=True)
                self.adb.shell("reboot", check=True)

        def success():
            if enable:
                self.log("已设置 4K UI (3840×2160 / DPI 640)")
                self.log("正在重启显示器...")
            else:
                self.log("已恢复 1080p UI (1920×1080 / DPI 320)")
                self.log("正在重启显示器...")

        def failure():
            self.chk_4k.blockSignals(True)
            self.chk_4k.setChecked(not enable)
            self.chk_4k.blockSignals(False)

        self._run_adb_action("4K UI", operation, success, failure)

    def _check_4k_state(self):
        """检测 Override size，存在且大于1080p则为4K模式"""
        if not getattr(self, "adb_connected", False):
            return
        result = {"is_4k": False}

        def operation():
            res = self.adb.shell("wm size", check=True)
            for line in res.split("\n"):
                if "Override size" not in line:
                    continue
                parts = line.split(":")[-1].strip().split("x")
                if len(parts) == 2:
                    w, h = int(parts[0]), int(parts[1])
                    result["is_4k"] = (w > 1920 or h > 1080)
                break

        def success():
            self.chk_4k.blockSignals(True)
            self.chk_4k.setChecked(result["is_4k"])
            self.chk_4k.blockSignals(False)

        self._run_adb_action("检测 4K UI", operation, success)

    def _export_log(self):
        path, _ = QFileDialog.getSaveFileName(
            self, "导出日志", f"mitv_log_{time.strftime('%Y%m%d_%H%M%S')}.txt", "文本文件 (*.txt)")
        if path:
            try:
                log_path = adb_runtime._log_path
                if log_path and os.path.isfile(log_path):
                    with _log_file_lock:
                        if adb_runtime._log_file:
                            adb_runtime._log_file.flush()
                    import shutil
                    shutil.copy2(log_path, path)
                else:
                    content = self.log_widget.toPlainText() if hasattr(self, "log_widget") else ""
                    with open(path, "w", encoding="utf-8") as stream:
                        stream.write(content)
                self.log(f"日志已导出: {path}")
            except Exception as e:
                self.log(f"导出失败: {e}")

    def _open_log_dir(self):
        log_dir = os.path.dirname(adb_runtime._log_path) if adb_runtime._log_path else get_log_dir()
        try:
            os.makedirs(log_dir, exist_ok=True)
        except OSError as e:
            self.log(f"无法创建日志目录: {e}")
            return
        if sys.platform == "win32":
            os.startfile(log_dir)
        elif sys.platform == "darwin":
            subprocess.Popen(["open", log_dir])
        else:
            subprocess.Popen(["xdg-open", log_dir])

    def _sync_source_page_connection_state(self):
        connected = bool(getattr(self, "adb_connected", False))
        state_buttons = getattr(self, "state_buttons", {})
        for key in ("mitv.tvplayer.hdmi.last.source", SOUND_OUTPUT_SETTINGS_KEY):
            for btn in state_buttons.get(key, {}).values():
                btn.setEnabled(connected)
        volume_entry = getattr(self, "sliders", {}).get("volume_music_speaker")
        if volume_entry is not None:
            volume_entry[0].setEnabled(connected)
        mute_btn = getattr(self, "sound_mute_btn", None)
        if mute_btn is not None:
            mute_btn.setEnabled(connected)

    def _reset_disconnected_ui_state(self):
        """断连时清理残留设备状态、防抖定时器和控件显示，避免旧值误导。"""
        for timer in getattr(self, "_slider_debounce_timers", {}).values():
            timer.stop()
        current_vals = getattr(self, "current_vals", None)
        if isinstance(current_vals, dict):
            current_vals.clear()
        for group in getattr(self, "state_buttons", {}).values():
            for btn in group.values():
                blocked = btn.blockSignals(True)
                try:
                    btn.setChecked(False)
                finally:
                    btn.blockSignals(blocked)
        mute_btn = getattr(self, "sound_mute_btn", None)
        if mute_btn is not None:
            blocked = mute_btn.blockSignals(True)
            try:
                mute_btn.setChecked(False)
            finally:
                mute_btn.blockSignals(blocked)
        for _slider, label in getattr(self, "sliders", {}).values():
            if label is not None:
                label.setText("--")
        for label_attr, fallback_text in (
            ("source_label", "未知"),
            ("sound_output_label", "未知"),
            ("picture_mode_hint_label", "当前场景：未连接"),
        ):
            label = getattr(self, label_attr, None)
            if label is not None:
                label.setText(fallback_text)
        for card in getattr(self, "color_gain_cards", ()):
            card.setVisible(False)
        hdr_tone_card = getattr(self, "hdr_tone_mapping_card", None)
        if hdr_tone_card is not None:
            hdr_tone_card.setVisible(False)
        chk_4k = getattr(self, "chk_4k", None)
        if chk_4k is not None:
            blocked = chk_4k.blockSignals(True)
            try:
                chk_4k.setChecked(False)
            finally:
                chk_4k.blockSignals(blocked)
        update_game_hint = getattr(self, "_update_game_mode_hint", None)
        if callable(update_game_hint):
            update_game_hint()
        banner = getattr(self, "_preset_banner", None)
        if banner is not None:
            banner.hide()

    def _on_status(self, text):
        text = normalize_status_text(text)
        adb_obj = getattr(self, "adb", None)
        if (
            adb_obj is not None
            and hasattr(adb_obj, "ip")
            and is_connected_status_text(text)
            and not str(getattr(adb_obj, "ip", "") or "").strip()
        ):
            return
        self.status_label.setText(text)
        was_connected = getattr(self, "adb_connected", False)
        is_scan_status = text.startswith("扫描")
        if not is_scan_status:
            self.adb_connected = is_connected_status_text(text)
            if was_connected != self.adb_connected:
                sync_source_conn = getattr(self, "_sync_source_page_connection_state", None)
                if callable(sync_source_conn):
                    sync_source_conn()
            # 连接状态变化时清除页面缓存
            if was_connected and not self.adb_connected:
                self._stop_source_polling()
                if hasattr(self, "_daemon_watch_debounce_timer"):
                    self._daemon_watch_debounce_timer.stop()
                if hasattr(self, "_pending_watch_pages"):
                    self._pending_watch_pages.clear()
                stop_watch = getattr(getattr(self, "adb", None), "stop_daemon_watch", None)
                if callable(stop_watch):
                    stop_watch()
                self._page_loaded.clear()
                self._hdr_last_state = None
                self._hdr_state_source = None
                self._update_hdr_memory_status_label("等待显示器连接")
                reset_ui = getattr(self, "_reset_disconnected_ui_state", None)
                if callable(reset_ui):
                    reset_ui()
            elif not was_connected and self.adb_connected:
                self._page_loaded.clear()
                self._hdr_last_state = None
                if hasattr(self, "_update_preset_banner"):
                    self._update_preset_banner()
                # 触发当前页面加载
                page = self.stackedWidget.currentWidget()
                if page:
                    self._on_page_changed(self.stackedWidget.currentIndex())
                # 连接后预加载画面页、游戏页与信号源与音频页数据（无论当前停在哪一页）
                self._refresh_pages(("picturePage", "gamePage", "sourcePage"), delay_ms=800)
                # 检测 4K 状态
                QTimer.singleShot(1500, self._check_4k_state)
                # 首次连接后同步 ADB 保活守护状态，工具页卡片不需要再手动点检测
                QTimer.singleShot(1800, self._check_guardian_status)
                QTimer.singleShot(2200, lambda: self._poll_hdr_memory_state("connected"))
        
        if "扫描中" in text:
            status_suffix = "正在扫描内网..."
            self.status_label.setStyleSheet("color: #b85c00; font-weight: bold; font-size: 14px;")
        elif "扫描完成" in text:
            status_suffix = text
            self.status_label.setStyleSheet("color: #b85c00; font-weight: bold; font-size: 14px;")
        elif "未连接" in text or "失败" in text or adb_text_has_disconnected_marker(text):
            status_suffix = "未连接"
            self.status_label.setStyleSheet("color: #d83b01; font-weight: bold; font-size: 14px;")
        elif "连接中" in text:
            status_suffix = "连接中"
            self.status_label.setStyleSheet("color: #b85c00; font-weight: bold; font-size: 14px;")
        elif "已连接" in text:
            status_suffix = f"已连接 ({text.replace('已连接: ', '')})"
            self.status_label.setStyleSheet("color: #107c41; font-weight: bold; font-size: 14px;")
        else:
            status_suffix = text
            self.status_label.setStyleSheet("color: #107c41; font-weight: bold; font-size: 14px;")
            
        self.setWindowTitle(f"{_window_title_base()} - {status_suffix}")

    def _show_message_box(self, mtype, title, text):
        w = MessageBox(title, text, self)
        try:
            w.yesButton.setText("知道了")
            w.cancelButton.hide()
            w.exec()
        finally:
            _safe_delete_later(w)

    def _prompt_guardian_migration(self):
        """检测到旧包名时提示升级。

        旧包（``GUARDIAN_LEGACY_PACKAGE``）与新包是两个不同的应用，不会自动互相
        替换；两者并存会同时写 ADB 相关设置、都可能重启 adbd，所以由桌面端卸载旧
        包并重新部署。

        这里是**单按钮提示而非询问**：卸载旧包是升级的必经步骤，用户没有第二个
        选择，"取消"只会留下一个持续干扰新版本的旧守护。所以隐藏 cancelButton，
        点掉即开始升级。
        """
        if getattr(self, "_guardian_migration_dialog_open", False):
            return
        self._guardian_migration_dialog_open = True
        try:
            box = MessageBox(
                "升级 ADB 保活守护",
                "检测到旧版本的 AdbGuardian，需要卸载后重新部署。\n\n"
                "升级过程会重启显示器的 ADB 连接，约 10 秒。",
                self,
            )
            try:
                box.yesButton.setText("立即升级")
                box.cancelButton.hide()
                box.exec()
            finally:
                box.deleteLater()
        finally:
            self._guardian_migration_dialog_open = False
        if not getattr(self, "_cleanup_done", False):
            self._migrate_guardian()


    def log(self, m):
        self.log_signal.emit(f"[{time.strftime('%H:%M:%S')}] {m}")

    def log_detail(self, m):
        self.detail_log_signal.emit(f"[{time.strftime('%H:%M:%S')}] {m}")

    # ===== 软件更新检查 =====

    def _maybe_auto_check_updates(self):
        if getattr(self, "_cleanup_done", False) or getattr(self, "is_forcing_exit", False):
            return
        if should_auto_check(load_settings()):
            self.check_for_updates(manual=False)

    def check_for_updates(self, manual=False):
        if getattr(self, "_update_check_in_progress", False):
            return
        if getattr(self, "_cleanup_done", False) or getattr(self, "is_forcing_exit", False):
            return
        self._update_check_in_progress = True
        btn = getattr(self, "btn_check_updates", None)
        if manual and btn is not None:
            btn.setEnabled(False)
        lbl = getattr(self, "update_status_label", None)
        if manual and lbl is not None:
            lbl.setText("正在检查更新…")

        def worker():
            try:
                info = fetch_update_manifest()
                self.update_check_finished.emit(bool(manual), info, "")
            except Exception as exc:
                self.update_check_finished.emit(bool(manual), None, str(exc))

        threading.Thread(target=worker, daemon=True, name="update-check").start()

    def _on_update_check_finished(self, manual, info, error_text):
        self._update_check_in_progress = False
        btn = getattr(self, "btn_check_updates", None)
        if btn is not None:
            btn.setEnabled(True)
        lbl = getattr(self, "update_status_label", None)

        if not manual:
            update_settings({"last_update_check_ts": int(time.time())})

        if info is None:
            if manual:
                if lbl is not None:
                    lbl.setText("检查更新失败（网络不可达），可直接打开 GitHub Releases 查看。")
                self.log(f"检查更新失败: {error_text}")
            else:
                self.log_detail(f"自动检查更新失败（已忽略）: {error_text}")
            self._sync_update_ui()
            return

        settings = load_settings()
        current_ver = get_app_version()
        decision = evaluate_update(
            info,
            current_version=current_ver,
            skipped_version=settings.get("skipped_update_version", ""),
            manual=bool(manual),
        )
        if decision == "update_available":
            self._available_update = info
            self._update_banner_dismissed = False
            if lbl is not None:
                lbl.setText(f"发现新版本 v{info.version}（点击查看更新内容或前往下载）。")
            self.log(f"发现新版本 v{info.version}")
            self._sync_update_ui()
            if manual:
                self.show_update_details_dialog()
        elif decision == "dev_build":
            self._available_update = info
            self._update_banner_dismissed = not bool(manual)
            if lbl is not None:
                lbl.setText(f"当前为开发版本，最新正式版为 v{info.version}。")
            self._sync_update_ui()
            if manual:
                self.show_update_details_dialog()
        elif decision == "skipped":
            self._available_update = None
            if lbl is not None:
                lbl.setText(f"已跳过版本 v{info.version}。")
            self._sync_update_ui()
        else:
            self._available_update = None
            if lbl is not None:
                lbl.setText(f"当前已是最新版本（v{current_ver}）。")
            if manual:
                self.log(f"检查更新完成：当前已是最新版本（v{current_ver}）")
            self._sync_update_ui()

    def open_available_update_release(self):
        if self._available_update is None:
            return
        QDesktopServices.openUrl(QUrl(RELEASES_PAGE_URL))

    def _sync_update_ui(self):
        info = self._available_update
        show_home_btn = info is not None and not self._update_banner_dismissed
        home_btn = getattr(self, "btn_home_update", None)
        if home_btn is not None:
            home_btn.setVisible(show_home_btn)
            if info is not None:
                home_btn.setText(f"发现新版本 v{info.version}")
                tooltip = f"点击前往 GitHub Releases 页面查看 v{info.version}"
                if info.notes:
                    tooltip = f"{tooltip}\n\n{info.notes}"
                home_btn.setToolTip(tooltip)
        view_btn = getattr(self, "btn_view_update", None)
        if view_btn is not None:
            view_btn.setVisible(info is not None)
        skip_btn = getattr(self, "btn_skip_update", None)
        if skip_btn is not None:
            skip_btn.setVisible(info is not None)

    def _open_update_from_tray(self):
        self.show_and_raise()
        self.show_update_details_dialog()

    def show_update_details_dialog(self):
        info = self._available_update
        if info is None:
            return
        notes = info.notes or "暂无详细更新说明，请前往 GitHub Releases 页面查看。"
        content = f"当前版本：{get_app_version()}\n最新版本：v{info.version}\n\n更新内容：\n{notes}"
        box = MessageBox(f"发现新版本 v{info.version}", content, self)
        try:
            box.yesButton.setText("前往下载页")
            box.cancelButton.setText("稍后再说")
            skip_btn = PushButton("跳过此版本", box.buttonGroup)
            skip_clicked = {"value": False}

            def on_skip():
                skip_clicked["value"] = True
                box.reject()

            skip_btn.clicked.connect(on_skip)
            box.buttonLayout.insertWidget(1, skip_btn)
            accepted = bool(box.exec())
        finally:
            _safe_delete_later(box)
        if skip_clicked["value"]:
            self.skip_available_update()
        elif accepted:
            QDesktopServices.openUrl(QUrl(RELEASES_PAGE_URL))

    def skip_available_update(self):
        info = self._available_update
        if info is None:
            return
        version = info.version
        update_settings({"skipped_update_version": version})
        self._available_update = None
        self._update_banner_dismissed = True
        lbl = getattr(self, "update_status_label", None)
        if lbl is not None:
            lbl.setText(f"已跳过版本 v{version}。")
        self.log(f"已跳过新版本提醒：v{version}")
        self._sync_update_ui()

    def dismiss_update_banner(self):
        self._update_banner_dismissed = True
        self._sync_update_ui()


    # ===== Pages Creators =====







    # ===== Helpers for Cards & Sections =====




    # ===== Control Setters =====








    _MODE_NAMES = {14: "标准", 10: "游戏", 9: "电影"}
























    # ===== ADB & Connect Slots =====


















    # ===== 按需数据加载 =====





    # ===== 页面按需加载 =====

    _PAGES_NEED_CONNECTION = {"picturePage", "gamePage", "sourcePage", "lightPage", "remotePage"}
