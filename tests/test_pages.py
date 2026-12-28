import os
import unittest
from types import SimpleNamespace
from unittest import mock

import _isolation  # noqa: F401  配置隔离：见 tests/_isolation.py

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt6.QtCore import QEvent, QPoint, QSize, QTime, Qt
from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import QAbstractButton, QApplication, QLabel, QWidget
from qfluentwidgets import PrimaryPushButton, PushButton, TransparentToolButton

from mimonitor_toolbox.pages import BASELINE_PRESET_ID
from mimonitor_toolbox.widgets import (
    AddPresetCard,
    AddTaskCard,
    AutoTaskCard,
    PresetCard,
)


_qt_application = QApplication.instance() or QApplication([])


class TrayTestBase(unittest.TestCase):
    """托盘相关测试的公共基类。

    用户名下的真实配置必须隔离：App() 构造时会读配置，任何一条没被 mock 到的
    写入路径都可能污染它（本项目已经踩过一次）。把配置路径指向临时文件后，
    无论调用方 import 的是哪个模块的 update_settings 都写不进真实配置。
    """

    def _app(self):
        from mimonitor_toolbox.main_window import App

        # 除了热键和托盘，还要挡掉启动自动连接：它由 QTimer.singleShot(900)
        # 排程，测试进程跑得久、processEvents 调得勤，会被翻出来真的去扫内网
        # 并 adb connect，那些进程会漏进 test_runtime 的进程计数里。
        with mock.patch.object(App, "register_global_hotkeys"), \
                mock.patch.object(App, "setup_tray"), \
                mock.patch.object(App, "_auto_connect_on_startup"), \
                mock.patch.object(App, "_maybe_auto_check_updates"):
            return App()

    def _tray_page_app(self):
        """构造 App 并让托盘页拿到真实几何：列表的行内按钮命中区是从右边缘
        算出来的，控件没被布局撑开时按钮会挤到左边，点击坐标就全错了。"""
        window = self._app()
        window.resize(1100, 820)
        window.stackedWidget.setCurrentWidget(window.tray_page)
        window.show()
        _qt_application.processEvents()
        return window

    def _close(self, window):
        window._cleanup_done = True
        # 停掉周期定时器再销毁。只 deleteLater 的话，这些定时器在对象真正被回收
        # 之前还会响 —— 实测会漏进 test_runtime 的进程计数里（那边统计整个窗口期
        # 内的所有 Popen 调用，多出几次就断言失败）。
        for name in ("adb_keepalive_timer", "adb_server_monitor_timer", "hdr_memory_timer",
                     "_hdr_mode_follow_timer", "_hdr_preset_slot_timer",
                     "_auto_task_timer", "_preset_sync_timer"):
            timer = getattr(window, name, None)
            if timer is not None:
                timer.stop()
        for timer in getattr(window, "_slider_debounce_timers", {}).values():
            timer.stop()
        window.hide()
        window.deleteLater()
        _qt_application.processEvents()

    def _settings_patches(self, settings):
        """同时 patch 两个模块的读写：load 在 main_window，写在各处。"""
        from mimonitor_toolbox import main_window as mw
        from mimonitor_toolbox import pages as pages_module

        return (
            mock.patch.object(mw, "load_settings", side_effect=lambda: dict(settings)),
            mock.patch.object(pages_module, "update_settings", side_effect=settings.update),
        )


class PageContractTests(unittest.TestCase):
    """捕获页面方法遗漏或被重新散落到主窗口的回归。"""

    def test_all_page_builders_are_owned_by_pages_mixin(self):
        from mimonitor_toolbox.pages import PagesMixin

        expected = {
            "setup_ui",
            "_make_home_page",
            "_make_picture_page",
            "_make_game_page",
            "_make_source_page",
            "_make_light_page",
            "_make_tray_page",
            "_make_preset_page",
            "_make_auto_task_page",
            "_make_tools_page",
            "_make_remote_page",
            "_add_slider",
            "_add_color_gain_slider",
            "_add_light_slider",
            "_btn_section",
        }

        self.assertTrue(expected.issubset(vars(PagesMixin)))

    def test_app_builds_all_pages_without_missing_module_dependencies(self):
        from mimonitor_toolbox.main_window import App

        with mock.patch.object(App, "register_global_hotkeys"), \
                mock.patch.object(App, "setup_tray"):
            window = App()

        expected = (
            "home_page",
            "picture_page",
            "game_page",
            "source_page",
            "light_page",
            "tools_page",
            "remote_page",
        )
        self.assertEqual(
            [name for name in expected if not hasattr(window, name)],
            [],
        )
        window._cleanup_done = True
        window.deleteLater()
        _qt_application.processEvents()

    def test_adb_cmd_and_shell_buttons_share_one_tool_card(self):
        from mimonitor_toolbox.main_window import App

        with mock.patch.object(App, "register_global_hotkeys"), \
                mock.patch.object(App, "setup_tray"):
            window = App()

        buttons = {
            button.text(): button
            for button in window.tools_page.findChildren(QAbstractButton)
        }
        self.assertIn("打开 ADB CMD", buttons)
        self.assertIn("进入 ADB Shell", buttons)
        self.assertIs(
            buttons["打开 ADB CMD"].parent(),
            buttons["进入 ADB Shell"].parent(),
        )
        window._cleanup_done = True
        window.deleteLater()
        _qt_application.processEvents()

    def test_non_game_mode_marks_game_feature_highlight_as_memory(self):
        from mimonitor_toolbox.main_window import App

        with mock.patch.object(App, "register_global_hotkeys"), \
                mock.patch.object(App, "setup_tray"):
            window = App()

        window._apply_polled_values({
            "picture_mode": 14,
            "picture_preset_scenario": 14,
            "front_sight_index": 0,
            "mt_game_dynamic_ft": 0,
            "mt_game_scope": 5,
            "mt_game_scope_night": 0,
        })

        hint = getattr(window, "game_mode_hint_label", None)
        self.assertIsNotNone(hint)
        self.assertIn("记忆值", hint.text())
        self.assertIn("当前未生效", hint.text())
        self.assertTrue(window.state_buttons["mt_game_scope"][5].isChecked())
        window._cleanup_done = True
        window.deleteLater()
        _qt_application.processEvents()

    def test_game_mode_marks_game_feature_highlight_as_current_value(self):
        from mimonitor_toolbox.main_window import App

        with mock.patch.object(App, "register_global_hotkeys"), \
                mock.patch.object(App, "setup_tray"):
            window = App()

        window._apply_polled_values({
            "picture_mode": 10,
            "picture_preset_scenario": 25,
            "front_sight_index": 1,
            "mt_game_dynamic_ft": 0,
            "mt_game_scope": 0,
            "mt_game_scope_night": 0,
        })

        hint = getattr(window, "game_mode_hint_label", None)
        self.assertIsNotNone(hint)
        self.assertIn("当前生效值", hint.text())
        window._cleanup_done = True
        window.deleteLater()
        _qt_application.processEvents()

    def test_zero_scenario_displays_dolby_vision_picture_mode(self):
        from mimonitor_toolbox.main_window import App

        with mock.patch.object(App, "register_global_hotkeys"), \
                mock.patch.object(App, "setup_tray"), \
                mock.patch.object(App, "_auto_connect_on_startup"):
            window = App()

        window._apply_polled_values({
            "picture_preset_scenario": 0,
            "picture_mode": 61,
        })

        self.assertEqual(window.picture_mode_hint_label.text(), "当前场景：Dolby Vision 自定义（61）")
        self.assertIn("FluentLabelBase", window.picture_mode_hint_label.styleSheet())
        self.assertTrue(all(not button.isChecked() for button in window.mode_btns.values()))
        self.assertFalse(window.hdr_tone_mapping_card.isHidden())

        # HDR 标准（18）与 HDR 游戏（16）应分别点亮「标准」「游戏」按钮并展示真实场景名
        window._apply_polled_values({"picture_preset_scenario": 18, "picture_mode": 18})
        self.assertEqual(window.picture_mode_hint_label.text(), "当前场景：HDR 标准（18）")
        self.assertTrue(window.mode_btns[14].isChecked())

        window._apply_polled_values({"picture_preset_scenario": 16, "picture_mode": 16})
        self.assertEqual(window.picture_mode_hint_label.text(), "当前场景：HDR 游戏（16）")
        self.assertTrue(window.mode_btns[10].isChecked())
        self.assertIn("当前生效值", window.game_mode_hint_label.text())

        window._cleanup_done = True
        window.deleteLater()
        _qt_application.processEvents()

    def test_ld_auto_dialog_opens_as_popup(self):
        from PyQt6.QtCore import QTimer

        from mimonitor_toolbox.main_window import App

        with mock.patch.object(App, "register_global_hotkeys"), \
                mock.patch.object(App, "setup_tray"), \
                mock.patch.object(App, "_auto_connect_on_startup"):
            window = App()

        # 分区控光设置已从工具页移到画面页精密控光行的模态弹窗里，
        # 样式与预设选项弹窗一致（开关行 + 底部关闭按钮）。
        self.assertEqual(window.ld_auto_settings_btn.text(), "自动控光设置")
        self.assertEqual(window.ld_memory_title_label.text(), "HDR/SDR 分区控光记忆")
        self.assertEqual(
            window.ld_device_title_label.text(),
            "托管到显示器端（支持其他信源 & 关软件生效）")
        self.assertIn("jar 状态", window.ld_jar_status_label.text())
        self.assertFalse(hasattr(window, "ld_jar_config_label"))
        self.assertFalse(hasattr(window, "ld_segmented"))

        window.show()
        _qt_application.processEvents()
        self.assertFalse(window.ld_auto_dialog.isVisible())
        seen_visible = []

        def _close_from_inside():
            seen_visible.append(window.ld_auto_dialog.isVisible())
            window.ld_auto_dialog.yesButton.click()

        # 模态 exec 期间用定时器从弹窗内部点「关闭」结束它
        QTimer.singleShot(0, _close_from_inside)
        window.ld_auto_settings_btn.click()
        _qt_application.processEvents()
        self.assertEqual(seen_visible, [True])
        self.assertFalse(window.ld_auto_dialog.isVisible())

        window._cleanup_done = True
        window.deleteLater()
        _qt_application.processEvents()

    def test_crosshair_toggle_lives_in_tools_page_and_defaults_on(self):
        """准星联动开关放在软件设置页（不在游戏页），且默认开启。"""
        from mimonitor_toolbox import display_features
        from mimonitor_toolbox.main_window import App

        with mock.patch.object(display_features, "load_settings", return_value={
            "crosshair_game_mode_only": True,
            "crosshair_memory": None,
        }), mock.patch.object(App, "register_global_hotkeys"), \
                mock.patch.object(App, "setup_tray"):
            window = App()

        tools_toggles = {
            button.text(): button
            for button in window.tools_page.findChildren(QAbstractButton)
        }
        game_toggles = {
            button.text(): button
            for button in window.game_page.findChildren(QAbstractButton)
        }
        self.assertIn("准星仅在游戏模式下生效", tools_toggles)
        self.assertTrue(tools_toggles["准星仅在游戏模式下生效"].isChecked())
        self.assertNotIn("准星仅在游戏模式下生效", game_toggles)
        window._cleanup_done = True
        window.deleteLater()
        _qt_application.processEvents()

    def test_polled_non_game_mode_triggers_crosshair_reconcile(self):
        """用遥控器改模式（非应用发起）后，页面刷新数据时也要纠正准星。"""
        from mimonitor_toolbox import display_features
        from mimonitor_toolbox.main_window import App

        settings = {"crosshair_game_mode_only": True, "crosshair_memory": None}

        with mock.patch.object(App, "register_global_hotkeys"), \
                mock.patch.object(App, "setup_tray"):
            window = App()

        window.adb_connected = True
        with mock.patch.object(display_features, "load_settings", side_effect=lambda: dict(settings)), \
                mock.patch.object(display_features, "update_settings", side_effect=settings.update), \
                mock.patch.object(window, "_apply_crosshair_mode_value") as apply_value:
            window._apply_polled_values({
                "picture_mode": 14,
                "front_sight_index": 3,
            })

        apply_value.assert_called_once()
        self.assertEqual(apply_value.call_args[0][0], 0)
        self.assertEqual(settings["crosshair_memory"], 3)
        window._cleanup_done = True
        window.deleteLater()
        _qt_application.processEvents()


class CountdownSettingsUiTests(TrayTestBase):
    """工具页的「倒计时时长」控件 —— 对齐 macOS 版 ToolsView。

    之前 Windows 侧只有开关、没有改时长的入口，值只能手改 config.json。

    整类共用**一个** App 实例：每个用例各建一次的话，共享 QApplication 的
   测试进程里生命周期太多，容易踩到 Qt 的回收竞态（实测会让全量跑不稳定）。
    """

    _window = None

    def setUp(self):
        if CountdownSettingsUiTests._window is None:
            CountdownSettingsUiTests._window = self._app()
        self.window = CountdownSettingsUiTests._window
        # 每个用例从同一档出发，避免互相影响
        self.window.countdown_seconds_slider.setValue(8)

    @classmethod
    def tearDownClass(cls):
        window = CountdownSettingsUiTests._window
        CountdownSettingsUiTests._window = None
        if window is None:
            return
        window._cleanup_done = True
        for name in ("adb_keepalive_timer", "adb_server_monitor_timer", "hdr_memory_timer",
                     "_hdr_mode_follow_timer", "_hdr_preset_slot_timer",
                     "_auto_task_timer", "_preset_sync_timer"):
            timer = getattr(window, name, None)
            if timer is not None:
                timer.stop()
        for timer in getattr(window, "_slider_debounce_timers", {}).values():
            timer.stop()
        window.hide()
        window.deleteLater()
        _qt_application.processEvents()

    def test_duration_slider_range_matches_macos(self):
        slider = self.window.countdown_seconds_slider
        self.assertEqual(slider.minimum(), 2, "下限 0.2 秒")
        self.assertEqual(slider.maximum(), 30, "上限 3.0 秒")
        self.assertEqual(slider.value(), 8, "默认 0.8 秒")
        self.assertEqual(self.window.countdown_seconds_label.text(), "0.8 秒")

    def test_duration_readout_format(self):
        self.window.countdown_seconds_slider.setValue(15)
        self.assertEqual(self.window.countdown_seconds_label.text(), "1.5 秒")
        self.window.countdown_seconds_slider.setValue(30)
        self.assertEqual(self.window.countdown_seconds_label.text(), "3.0 秒")

    def test_duration_committed_as_seconds_after_debounce(self):
        """滑杆是整数控件（十分之一秒），落盘要换算回秒。"""
        from mimonitor_toolbox import pages as pages_module

        written = {}
        with mock.patch.object(pages_module, "update_settings",
                               side_effect=written.update):
            self.window.countdown_seconds_slider.setValue(24)
            self.window._countdown_seconds_timer.stop()
            self.window._countdown_seconds_timer.timeout.emit()

        self.assertAlmostEqual(written.get("hotkey_countdown_seconds"), 2.4)

    def test_duration_controls_disabled_with_countdown_off(self):
        """关掉倒计时开关时，时长那一行禁用 + 整体降到 40% 透明
        （对齐 macOS 的 .disabled + .opacity(0.4)）。"""
        from mimonitor_toolbox.pages import COUNTDOWN_DISABLED_OPACITY

        window = self.window
        row = window.countdown_seconds_row

        window._sync_countdown_enabled_ui(True)
        self.assertTrue(row.isEnabled())
        self.assertIsNone(row.graphicsEffect())

        window._sync_countdown_enabled_ui(False)
        self.assertFalse(row.isEnabled())
        self.assertIsNotNone(row.graphicsEffect())
        self.assertAlmostEqual(row.graphicsEffect().opacity(),
                               COUNTDOWN_DISABLED_OPACITY)
        window._sync_countdown_enabled_ui(True)

    def test_duration_floor_above_setting_clamp(self):
        """设置层把 delay 钳到 ≥0.1（tests/test_display_features.py 锁着）；
        滑杆下限 0.2 天然满足，这里守住别把它放开。"""
        self.window.countdown_seconds_slider.setValue(1)
        self.assertEqual(self.window.countdown_seconds_slider.value(), 2)

    def test_scan_settings_dialog_saves_selection(self):
        from mimonitor_toolbox import pages as pages_module

        window = self.window
        settings = {"scan_force_devices": [], "scan_block_devices": [],
                    "scan_force_subnets": []}
        fake_dialog = mock.MagicMock()
        fake_dialog.exec.return_value = True
        fake_dialog.force_devices.return_value = ["vEthernet (External)"]
        fake_dialog.block_devices.return_value = ["以太网"]
        fake_dialog.force_subnets.return_value = ["192.168.1.0/24"]

        with mock.patch.object(pages_module, "enumerate_windows_adapter_addresses",
                               return_value=[]), \
                mock.patch.object(pages_module, "ScanSettingsDialog",
                                  return_value=fake_dialog) as dialog_cls, \
                mock.patch.object(pages_module, "update_settings",
                                  side_effect=settings.update):
            window._open_scan_settings()

        self.assertEqual(settings["scan_force_devices"], ["vEthernet (External)"])
        self.assertEqual(settings["scan_block_devices"], ["以太网"])
        self.assertEqual(settings["scan_force_subnets"], ["192.168.1.0/24"])
        dialog_cls.assert_called_once()

    def test_scan_settings_dialog_is_opened_with_the_enumerated_adapters(self):
        from mimonitor_toolbox import pages as pages_module

        record = SimpleNamespace(interface_name="vEthernet (External)")
        fake_dialog = mock.MagicMock()
        fake_dialog.exec.return_value = False

        with mock.patch.object(pages_module, "enumerate_windows_adapter_addresses",
                               return_value=[record]), \
                mock.patch.object(pages_module, "ScanSettingsDialog",
                                  return_value=fake_dialog) as dialog_cls, \
                mock.patch.object(pages_module, "update_settings") as update:
            self.window._open_scan_settings()

        self.assertEqual(dialog_cls.call_args[0][0], [record])
        # 取消不该写设置
        update.assert_not_called()

    def test_scan_settings_still_opens_when_enumeration_fails(self):
        from mimonitor_toolbox import pages as pages_module

        fake_dialog = mock.MagicMock()
        fake_dialog.exec.return_value = False

        with mock.patch.object(pages_module, "enumerate_windows_adapter_addresses",
                               side_effect=RuntimeError("boom")), \
                mock.patch.object(pages_module, "ScanSettingsDialog",
                                  return_value=fake_dialog) as dialog_cls:
            self.window._open_scan_settings()

        self.assertEqual(dialog_cls.call_args[0][0], [])

    def test_hdr_source_and_memory_options_have_plain_labels(self):
        window = self.window
        options = [window.hdr_target_combo.itemText(i)
                   for i in range(window.hdr_target_combo.count())]
        self.assertEqual(options[0], "自动识别")
        self.assertEqual(window.ld_memory_title_label.text(), "HDR/SDR 分区控光记忆")
        self.assertEqual(window.chk_freesync_mode_memory.text(), "FreeSync Pro 模式记忆")

    def test_stale_target_display_shows_a_plain_disconnected_item(self):
        """存过的目标屏枚举不到时补的那一项是我们自己的文案，不该带括号。

        下拉里其余项是 Windows 给的设备名，可能自带括号 —— 那条不该被断言钉住。
        """
        from mimonitor_toolbox import pages as pages_module

        settings = {"hdr_target_display_id": "gone"}
        with mock.patch.object(pages_module, "load_settings",
                               side_effect=lambda: dict(settings)):
            window = self._app()
        try:
            options = [window.hdr_target_combo.itemText(i)
                       for i in range(window.hdr_target_combo.count())]
            self.assertIn("显示器已断开", options)
            self.assertFalse(any("（" in text or "(" in text for text in options))
        finally:
            self._close(window)

    def test_opening_the_dropdown_re_enumerates_displays(self):
        """展开下拉要重新枚举：显示器是运行期会变的，不能只在建页面时枚举一次。"""
        from mimonitor_toolbox import pages as pages_module

        first = [{"device_name": r"\\.\DISPLAY1", "device_id": "ID1",
                  "label": "XMI3009 · 屏幕 1"}]
        second = first + [{"device_name": r"\\.\DISPLAY2", "device_id": "ID2",
                           "label": "ZAKO99 · 屏幕 2"}]
        with mock.patch.object(pages_module, "list_windows_displays", return_value=first):
            window = self._app()
        try:
            combo = window.hdr_target_combo
            self.assertEqual(combo.count(), 2)          # 建页面时枚举到的
            with mock.patch.object(pages_module, "list_windows_displays",
                                   return_value=second):
                window._reload_hdr_target_displays()    # 展开下拉前走的就是它
            self.assertEqual(combo.count(), 3)
            self.assertEqual(combo.itemText(2), "ZAKO99 · 屏幕 2")
            self.assertEqual(combo.currentIndex(), 0)   # 刷新不能把用户的选择弄丢
        finally:
            self._close(window)

    def test_refreshable_combo_runs_the_callback_before_showing_the_menu(self):
        from qfluentwidgets import ComboBox

        from mimonitor_toolbox.widgets import RefreshableComboBox

        combo = RefreshableComboBox()
        combo.addItem("自动识别")
        calls = []
        combo.setBeforePopup(lambda: calls.append("refresh"))
        with mock.patch.object(ComboBox, "_showComboMenu") as base:
            combo._showComboMenu()
        self.assertEqual(calls, ["refresh"])
        base.assert_called_once()

    def test_hdr_source_tooltip_describes_vendor_matching_without_a_year(self):
        """文案不该出现年份/机型：软件是给 2026 用的，识别依据只是 EDID 厂商码。"""
        tooltip = self.window.hdr_target_combo.toolTip()
        self.assertIn("XMI", tooltip)
        self.assertNotIn("2025", tooltip)
        self.assertNotIn("G Pro", tooltip)

    def test_display_enumeration_failure_does_not_break_the_page(self):
        """枚举显示器是 Win32 调用：抛异常也不该带走整个设置页（之前没有兜底）。"""
        from mimonitor_toolbox import pages as pages_module

        with mock.patch.object(pages_module, "list_windows_displays",
                               side_effect=OSError("enum boom")):
            window = self._app()
        try:
            combo = window.hdr_target_combo
            self.assertEqual([combo.itemText(i) for i in range(combo.count())], ["自动识别"])
            self.assertGreaterEqual(combo.width(), 300)
        finally:
            self._close(window)


class TrayMenuTests(TrayTestBase):
    """托盘右键菜单：目录、取值联动、菜单结构与左右键分流。"""

    def _patch_tray_items(self, items):
        from mimonitor_toolbox import main_window as mw

        return mock.patch.object(
            mw, "load_settings", return_value={"tray_items": list(items)}
        )

    def test_catalog_covers_options_and_steppers(self):
        window = self._app()
        catalog = {e["id"]: e for e in window.tray_entry_catalog()}

        self.assertEqual(catalog["picture_mode"]["kind"], "options")
        self.assertEqual(catalog["picture_mode"]["label"], "画面模式")
        self.assertIn((14, "标准"), catalog["picture_mode"]["options"])
        self.assertEqual(catalog["backlight"]["kind"], "stepper")
        self.assertEqual(catalog["backlight"]["max"], 100)
        self.assertEqual(catalog["volume"]["kind"], "stepper")
        self.assertEqual(catalog["volume"]["min"], 0)
        self.assertEqual(catalog["volume"]["max"], 100)
        self.assertEqual(catalog["volume"]["step"], 5)
        self.assertEqual(catalog["memc"]["kind"], "options")
        self.assertEqual(catalog["memc"]["label"], "运动补偿")
        self.assertEqual(catalog["memc"]["options"], [(0, "关"), (1, "低"), (2, "中"), (3, "高")])
        self._close(window)

    def test_source_page_has_volume_slider_and_mute_button_synced_with_connection(self):
        window = self._app()
        try:
            self.assertIn("volume_music_speaker", window.sliders)
            volume_slider, _ = window.sliders["volume_music_speaker"]
            mute_btn = window.sound_mute_btn

            self.assertFalse(volume_slider.isEnabled())
            self.assertFalse(mute_btn.isEnabled())

            window.adb_connected = True
            window._sync_source_page_connection_state()
            self.assertTrue(volume_slider.isEnabled())
            self.assertTrue(mute_btn.isEnabled())
            self.assertEqual(window.chk_show_volume_osd.text(), "调节显示器音量时显示音量条")
        finally:
            self._close(window)

    def test_entry_value_reads_current_values(self):
        window = self._app()
        window.current_vals.update({"picture_mode": 10, "picture_backlight": 42})

        self.assertEqual(window.tray_entry_value("picture_mode"), 10)
        self.assertEqual(window.tray_entry_value("backlight"), 42)
        self.assertIsNone(window.tray_entry_value("color_space"))
        self.assertIsNone(window.tray_entry_value("does_not_exist"))
        self._close(window)

    def test_apply_option_invokes_matching_executor(self):
        window = self._app()
        window.adb_connected = True
        with mock.patch.object(window, "_set_mode") as set_mode:
            window.tray_apply_option("picture_mode", 10)

        set_mode.assert_called_once_with(10, "游戏")
        self._close(window)

    def test_apply_option_skips_when_already_selected(self):
        window = self._app()
        window.adb_connected = True
        window.current_vals["picture_mode"] = 10
        with mock.patch.object(window, "_set_mode") as set_mode:
            window.tray_apply_option("picture_mode", 10)
            set_mode.assert_not_called()

        # 同信号源：若当前已在外部信号源画面，不重复切换；若当前在内置 App，切回该信号源
        window.current_vals["mitv.tvplayer.hdmi.last.source"] = 23

        def sync_run(_title, operation, success, failure):
            try:
                operation()
            except Exception:
                failure()
            else:
                success()

        with mock.patch.object(window, "_run_adb_action", side_effect=sync_run), \
                mock.patch.object(window.adb, "is_displaying_external_source", return_value=True), \
                mock.patch.object(window.adb, "set_input_source") as set_src, \
                mock.patch.object(window.adb, "refresh_pq") as refresh_pq:
            window.tray_apply_option("input_source", 23)
            set_src.assert_not_called()
            refresh_pq.assert_not_called()

        with mock.patch.object(window, "_run_adb_action", side_effect=sync_run), \
                mock.patch.object(window.adb, "is_displaying_external_source", return_value=False), \
                mock.patch.object(window.adb, "set_input_source") as set_src, \
                mock.patch.object(window.adb, "refresh_pq") as refresh_pq:
            window.tray_apply_option("input_source", 23)
            set_src.assert_called_once_with(23, check=True)
            refresh_pq.assert_called_once_with(check=True)

        # 切换到不同信号源：直接走正常切换路径
        with mock.patch.object(window, "_set") as set_fn:
            window.tray_apply_option("input_source", 29)
            set_fn.assert_called_once_with("mitv.tvplayer.hdmi.last.source", 29, "信号源: DP")
        self._close(window)

    def test_set_value_clamps_and_uses_debounce_path(self):
        window = self._app()
        window.adb_connected = True
        with mock.patch.object(window, "_stage_adjustable_display_value") as stage:
            window.tray_set_value("backlight", 45)
            window.tray_set_value("backlight", 999)
        self.assertEqual([c.args[2] for c in stage.call_args_list], [45, 100])

        with mock.patch.object(window, "_stage_adjustable_display_value") as stage2:
            window.adb_connected = False
            window.tray_set_value("backlight", 45)
        stage2.assert_not_called()
        self._close(window)

    def test_menu_entries_and_numeric_float_card(self):
        """取值型是勾选子菜单；数值型悬停弹独立圆角浮条，数值留在条目文字里。"""
        from mimonitor_toolbox.widgets import TrayOptionMenu, TraySliderCard

        window = self._app()
        window.status_label.setText("已连接")
        window.current_vals.update({"picture_mode": 10, "picture_backlight": 42})

        with self._patch_tray_items(["picture_mode", "backlight"]):
            menu = window.build_tray_menu()

        actions = menu.menuActions()
        self.assertEqual(actions[0].text(), "已连接")
        self.assertFalse(actions[0].isEnabled())
        self.assertIn("显示主窗口", [a.text() for a in actions])
        self.assertIn("退出程序", [a.text() for a in actions])

        submenus = menu._subMenus
        self.assertEqual(
            [m.title().strip() for m in submenus], ["画面模式", "背光   42"]
        )
        self.assertIsInstance(submenus[0], TrayOptionMenu)
        self.assertIsInstance(submenus[1], TraySliderCard)

        # 取值型：打勾列表
        option_items = submenus[0].menuActions()
        self.assertEqual([a.text() for a in option_items], ["标准", "游戏", "电影"])
        self.assertTrue(next(a for a in option_items if a.text() == "游戏").isChecked())

        # 数值型：一张浮条卡片，数值显示在父菜单那一行上
        card = submenus[1]
        self.assertEqual(card.view.count(), 1)
        self.assertIs(card.view.itemWidget(card.view.item(0)), card.row)
        self.assertEqual(card.row.value(), 42)
        self.assertEqual(card.row.slider.value(), 42)
        self.assertEqual(card.menuItem.text().strip(), "背光   42")

        with mock.patch.object(window, "tray_set_value") as set_value:
            card.row.slider.setValue(51)  # 背光 min=1 step=5，51 在网格上
        set_value.assert_called_once_with("backlight", 51)
        self.assertEqual(card.menuItem.text().strip(), "背光   51",
                         "拖动时数值要实时跟到托盘那一行")
        self._close(window)

    def test_numeric_entry_expands_card_on_click(self):
        """悬停之外再给一个明确入口：点这一行也把浮条弹出来。

        普通条目点击会关掉整条菜单，数值条目不该跟着关 —— 浮条是挂在菜单这个
        Popup 链上的，菜单没了浮条也没了。
        """
        from mimonitor_toolbox.widgets import TrayMenu, TraySliderCard

        window = self._app()
        window.status_label.setText("已连接")
        window.adb_connected = True
        window.current_vals.update({"picture_backlight": 42})

        with self._patch_tray_items(["backlight"]):
            menu = window.build_tray_menu()

        self.assertIsInstance(menu, TrayMenu)
        card = menu._subMenus[0]
        self.assertIsInstance(card, TraySliderCard)

        # _onShowMenuTimeOut 会先看父菜单是不是隐藏着，先让它真的显示出来
        menu.show()
        _qt_application.processEvents()
        try:
            with mock.patch.object(TraySliderCard, "exec") as card_exec, \
                    mock.patch.object(menu, "_hideMenu") as hide_menu:
                menu._onItemClicked(card.menuItem)

            card_exec.assert_called_once()
            hide_menu.assert_not_called()
            self.assertIs(menu.lastHoverSubMenuItem, card.menuItem)
            self.assertFalse(menu.timer.isActive(), "点击后不该再等悬停的 400ms")
        finally:
            menu.close()
            menu.deleteLater()
            _qt_application.processEvents()
        self._close(window)

    def test_plain_entry_keeps_default_click_path(self):
        """只有数值条目被接管；状态行这种普通条目要保持库的原有行为。"""
        from mimonitor_toolbox.widgets import TrayMenu

        window = self._app()
        window.status_label.setText("已连接")

        with self._patch_tray_items(["backlight"]):
            menu = window.build_tray_menu()

        self.assertIsInstance(menu, TrayMenu)
        status_item = menu.view.item(0)
        # patch 真正实现它的 RoundMenu，而不是 MRO 中间的 SystemTrayMenu：
        # 后者并没有定义这个方法，patch 退出时会往它身上塞一个残留属性
        from qfluentwidgets import RoundMenu

        with mock.patch.object(RoundMenu, "_onItemClicked") as parent_click:
            menu._onItemClicked(status_item)
        parent_click.assert_called_once_with(status_item)
        self._close(window)

    def test_empty_configuration_shows_hint(self):
        window = self._app()
        with self._patch_tray_items([]):
            menu = window.build_tray_menu()

        texts = [a.text() for a in menu.menuActions()]
        self.assertTrue(any("添加快捷项" in t for t in texts))
        self.assertEqual(menu._subMenus, [])
        self._close(window)

    def test_tray_presets_submenu_shows_checked_active_and_triggers_switch(self):
        from mimonitor_toolbox import display_features as display_module
        from mimonitor_toolbox import main_window as mw
        from mimonitor_toolbox.presets import BASELINE_PRESET_ID
        from mimonitor_toolbox.widgets import TrayOptionMenu

        window = self._app()
        try:
            settings = {
                "tray_items": ["backlight"],
                "tray_presets": ["p2", BASELINE_PRESET_ID],
                "presets": [
                    {"id": "p1", "name": "电影", "values": {}},
                    {"id": "p2", "name": "办公", "values": {}},
                ],
                "active_preset_id": "p2",
                "preset_snapshot": {"source": "办公", "values": {"picture_mode": 14}},
            }
            window.adb_connected = True
            with mock.patch.object(mw, "load_settings", side_effect=lambda: dict(settings)), \
                    mock.patch.object(display_module, "load_settings", side_effect=lambda: dict(settings)):
                menu = window.build_tray_menu()

            preset_menu = menu._subMenus[0]
            self.assertIsInstance(preset_menu, TrayOptionMenu)
            self.assertEqual(preset_menu.title(), "预设模式")
            actions = preset_menu.menuActions()
            self.assertEqual([a.text() for a in actions], ["无预设", "办公"])
            self.assertFalse(actions[0].isChecked())
            self.assertTrue(actions[1].isChecked())
            self.assertTrue(actions[0].isEnabled())

            # 再点当前预设应为无操作；点「无预设」触发退回基准
            with mock.patch.object(window, "_preset_apply") as apply_preset, \
                    mock.patch.object(window, "_preset_restore_baseline") as restore, \
                    mock.patch.object(mw, "load_settings", side_effect=lambda: dict(settings)), \
                    mock.patch.object(display_module, "load_settings", side_effect=lambda: dict(settings)):
                actions[1].trigger()
                apply_preset.assert_not_called()
                actions[0].trigger()
                restore.assert_called_once()

            # 激活某预设但无快照时，「无预设」仍可点击以退出当前预设
            settings["preset_snapshot"] = None
            with mock.patch.object(mw, "load_settings", side_effect=lambda: dict(settings)), \
                    mock.patch.object(display_module, "load_settings", side_effect=lambda: dict(settings)):
                menu_no_snap = window.build_tray_menu()
            self.assertTrue(menu_no_snap._subMenus[0].menuActions()[0].isEnabled())
        finally:
            self._close(window)

    def test_tray_presets_only_suppresses_empty_hint(self):
        from mimonitor_toolbox import main_window as mw

        window = self._app()
        try:
            settings = {
                "tray_items": [],
                "tray_presets": ["p1"],
                "presets": [{"id": "p1", "name": "电影", "values": {}}],
            }
            with mock.patch.object(mw, "load_settings", return_value=settings):
                menu = window.build_tray_menu()
            texts = [a.text() for a in menu.menuActions()]
            self.assertFalse(any("添加快捷项" in t for t in texts))
            self.assertEqual([m.title() for m in menu._subMenus], ["预设模式"])
        finally:
            self._close(window)

    def test_context_click_opens_menu_and_left_click_toggles_window(self):
        from PyQt6.QtWidgets import QSystemTrayIcon

        window = self._app()
        with mock.patch.object(window, "popup_tray_menu") as popup:
            window.on_tray_activated(QSystemTrayIcon.ActivationReason.Context)
        popup.assert_called_once()

        with mock.patch.object(window, "show_and_raise") as show, \
                mock.patch.object(window, "isVisible", return_value=False):
            window.on_tray_activated(QSystemTrayIcon.ActivationReason.Trigger)
        show.assert_called_once()
        self._close(window)

    def test_customization_add_remove_and_move(self):
        window = self._app()
        settings = {"tray_items": ["picture_mode", "backlight"]}
        with self._settings_patches(settings)[0], self._settings_patches(settings)[1]:
            window._tray_add_item("color_space")
            self.assertEqual(
                settings["tray_items"], ["picture_mode", "backlight", "color_space"]
            )

            window._tray_move_item("color_space", -1)
            self.assertEqual(
                settings["tray_items"], ["picture_mode", "color_space", "backlight"]
            )

            window._tray_remove_item("picture_mode")
            self.assertEqual(settings["tray_items"], ["color_space", "backlight"])

            window._tray_move_item("color_space", -1)  # 已在首位，不变
            self.assertEqual(settings["tray_items"], ["color_space", "backlight"])
        self._close(window)


class TrayPageTests(TrayTestBase):
    """托盘菜单页：纯 item 列表 + 委托绘制 + 行内 ▲▼✕。"""

    def _prepare_list(self, widget, width=460):
        """给列表一个真实宽度：命中区是从右边缘往左算的，控件过窄时三个按钮
        会挤到左边，连"点文字区"都会落进按钮里（测试里踩过）。"""
        widget.setFixedWidth(width)
        _qt_application.processEvents()

    def _click_zone(self, widget, row, zone):
        """按委托绘制用的同一份矩形，取该行某按钮的中心点（视口坐标）。"""
        self._prepare_list(widget)
        rect = widget.visualRect(widget.model().index(row, 0))
        up_rect, down_rect, close_rect = widget.delegate.row_action_rects(rect)
        target = {"up": up_rect, "down": down_rect, "close": close_rect}[zone]
        return target.center()

    def test_customization_lives_on_its_own_page(self):
        window = self._tray_page_app()

        self.assertEqual(window.tray_page.objectName(), "trayPage")
        self.assertTrue(window.tray_page.isAncestorOf(window.tray_enabled_list))
        for widget in (window.tray_enabled_list, window.tray_empty_hint):
            self.assertFalse(window.tools_page.isAncestorOf(widget))
        self.assertEqual(
            [window.tray_enabled_list.item(i).data(Qt.ItemDataRole.UserRole)
             for i in range(window.tray_enabled_list.count())],
            ["picture_mode", "local_dimming", "backlight"],
        )
        self._close(window)

    def test_enabled_list_has_no_item_widgets(self):
        """必须纯 item：行控件会吞鼠标事件（拖不动），而给控件设透传又会
        连带屏蔽子控件（✕ 点不动）——这是上一版的两个 bug 的根因。"""
        window = self._tray_page_app()
        widget = window.tray_enabled_list

        self.assertGreater(widget.count(), 0)
        for index in range(widget.count()):
            self.assertIsNone(widget.itemWidget(widget.item(index)))
        self._close(window)

    def test_drag_prerequisites_are_enabled(self):
        from PyQt6.QtWidgets import QAbstractItemView

        window = self._tray_page_app()
        widget = window.tray_enabled_list

        self.assertEqual(
            widget.selectionMode(), QAbstractItemView.SelectionMode.SingleSelection
        )
        self.assertTrue(widget.dragEnabled())
        self.assertEqual(
            widget.dragDropMode(), QAbstractItemView.DragDropMode.InternalMove
        )
        self.assertEqual(widget.defaultDropAction(), Qt.DropAction.MoveAction)
        # 委托靠 State_MouseOver 画悬停底色，而它默认不投递，必须显式开
        self.assertTrue(widget.viewport().testAttribute(Qt.WidgetAttribute.WA_Hover))
        self.assertTrue(widget.viewport().hasMouseTracking())
        self._close(window)

    def _standalone_list(self):
        """独立列表：测试里主窗口内的托盘页拿不到可见几何（视口恒为 100），
        命中区是从右边缘算的，控件没撑开就全挤在左边，点击坐标全错。
        独立窗口下的几何是真实的，因此点击路径在这里测。"""
        from PyQt6.QtWidgets import QListWidgetItem

        from mimonitor_toolbox.widgets import TRAY_ROW_HEIGHT, TrayItemList

        widget = TrayItemList()
        widget.resize(460, 200)
        for entry_id, label in (
            ("picture_mode", "画面模式"),
            ("local_dimming", "精密控光"),
            ("backlight", "背光"),
        ):
            item = QListWidgetItem(label, widget)
            item.setSizeHint(QSize(0, TRAY_ROW_HEIGHT))
            item.setData(Qt.ItemDataRole.UserRole, entry_id)
            widget.addItem(item)
        widget.show()
        _qt_application.processEvents()
        return widget

    def _dispose(self, widget):
        widget.hide()
        widget.deleteLater()
        _qt_application.processEvents()

    def test_clicking_close_emits_remove_request(self):
        widget = self._standalone_list()
        received = []
        widget.remove_requested.connect(received.append)

        QTest.mouseClick(
            widget.viewport(), Qt.MouseButton.LeftButton,
            Qt.KeyboardModifier.NoModifier, self._click_zone(widget, 1, "close"),
        )
        _qt_application.processEvents()

        self.assertEqual(received, ["local_dimming"])
        self._dispose(widget)

    def test_clicking_up_and_down_emit_move_requests(self):
        widget = self._standalone_list()
        received = []
        widget.move_requested.connect(lambda eid, d: received.append((eid, d)))

        QTest.mouseClick(
            widget.viewport(), Qt.MouseButton.LeftButton,
            Qt.KeyboardModifier.NoModifier, self._click_zone(widget, 1, "up"),
        )
        _qt_application.processEvents()
        QTest.mouseClick(
            widget.viewport(), Qt.MouseButton.LeftButton,
            Qt.KeyboardModifier.NoModifier, self._click_zone(widget, 1, "down"),
        )
        _qt_application.processEvents()

        self.assertEqual(received, [("local_dimming", -1), ("local_dimming", 1)])
        self._dispose(widget)

    def test_first_row_up_and_last_row_down_emit_nothing(self):
        widget = self._standalone_list()
        received = []
        widget.move_requested.connect(lambda eid, d: received.append((eid, d)))

        QTest.mouseClick(
            widget.viewport(), Qt.MouseButton.LeftButton,
            Qt.KeyboardModifier.NoModifier, self._click_zone(widget, 0, "up"),
        )
        QTest.mouseClick(
            widget.viewport(), Qt.MouseButton.LeftButton,
            Qt.KeyboardModifier.NoModifier, self._click_zone(widget, 2, "down"),
        )
        _qt_application.processEvents()

        self.assertEqual(received, [])
        self._dispose(widget)

    def test_clicking_row_body_emits_nothing(self):
        """点文字区不应误触（防命中区过贪）。"""
        widget = self._standalone_list()
        self._prepare_list(widget)
        received = []
        widget.remove_requested.connect(received.append)
        widget.move_requested.connect(lambda eid, d: received.append((eid, d)))

        rect = widget.visualRect(widget.model().index(1, 0))
        body_pos = QPoint(rect.left() + 12, rect.center().y())
        QTest.mouseClick(
            widget.viewport(), Qt.MouseButton.LeftButton,
            Qt.KeyboardModifier.NoModifier, body_pos,
        )
        _qt_application.processEvents()

        self.assertEqual(received, [])
        self._dispose(widget)

    def test_page_reacts_to_list_signals(self):
        """页面把列表信号接到增删改上，并且改动会落盘。"""
        window = self._app()
        settings = {"tray_items": ["picture_mode", "local_dimming", "backlight"]}
        widget = window.tray_enabled_list

        with self._settings_patches(settings)[0], self._settings_patches(settings)[1]:
            widget.remove_requested.emit("local_dimming")
            self.assertEqual(settings["tray_items"], ["picture_mode", "backlight"])

            widget.move_requested.emit("backlight", -1)
            self.assertEqual(settings["tray_items"], ["backlight", "picture_mode"])

            widget.reorder_finished.emit()
            self.assertEqual(settings["tray_items"], ["backlight", "picture_mode"])
        self._close(window)

    def test_hit_zones_are_exact_and_disjoint(self):
        from PyQt6.QtCore import QRect

        from mimonitor_toolbox.widgets import TrayItemList

        widget = TrayItemList()
        widget.resize(360, 120)
        delegate = widget.delegate
        item_rect = QRect(0, 0, 360, 38)
        up_rect, down_rect, close_rect = delegate.row_action_rects(item_rect)

        self.assertEqual(delegate.hit_action(item_rect, close_rect.center()), "close")
        self.assertEqual(delegate.hit_action(item_rect, up_rect.center()), "up")
        self.assertEqual(delegate.hit_action(item_rect, down_rect.center()), "down")
        self.assertFalse(up_rect.intersects(down_rect))
        self.assertFalse(down_rect.intersects(close_rect))
        self.assertIsNone(delegate.hit_action(item_rect, QPoint(60, 19)))
        widget.deleteLater()
        _qt_application.processEvents()

    def test_reorder_persists_after_drag(self):
        """内部拖动不发 rowsMoved，落盘必须挂在 startDrag 之后。"""
        from mimonitor_toolbox.widgets import TrayItemList

        window = self._tray_page_app()
        settings = {"tray_items": ["picture_mode", "local_dimming", "backlight"]}
        widget = window.tray_enabled_list

        with self._settings_patches(settings)[0], self._settings_patches(settings)[1]:
            # 桩掉 super().startDrag：真拖动在 offscreen 下会阻塞在嵌套事件循环
            with mock.patch.object(
                TrayItemList, "startDrag", autospec=True, side_effect=lambda self, actions: None
            ):
                widget.startDrag(Qt.DropAction.MoveAction)
            # 模拟拖动结果：首项挪到末尾
            widget.addItem(widget.takeItem(0))
            widget.reorder_finished.emit()
            _qt_application.processEvents()

        self.assertEqual(
            settings["tray_items"], ["local_dimming", "backlight", "picture_mode"]
        )
        self._close(window)

    def test_available_switches_are_not_rebuilt(self):
        """「可添加」控件只建一次：重建会重置开关动画、让鼠标下的控件消失
        （拖动时下方开关抽搐的观感来源之一）。"""
        window = self._tray_page_app()
        before = {k: id(v) for k, v in window._tray_switches.items()}

        settings = {"tray_items": ["picture_mode", "local_dimming", "backlight"]}
        with self._settings_patches(settings)[0], self._settings_patches(settings)[1]:
            window._tray_move_item("backlight", -1)
            window._tray_remove_item("local_dimming")
            window._tray_add_item("color_space")

        after = {k: id(v) for k, v in window._tray_switches.items()}
        self.assertEqual(before, after, "开关控件被重建了")
        self._close(window)

    def test_switches_track_enabled_items(self):
        window = self._app()
        settings = {"tray_items": ["picture_mode", "backlight"]}

        with self._settings_patches(settings)[0]:
            window._tray_sync_switches()

        self.assertTrue(window._tray_switches["picture_mode"].isChecked())
        self.assertTrue(window._tray_switches["backlight"].isChecked())
        self.assertFalse(window._tray_switches["color_space"].isChecked())
        self._close(window)

    def test_enabled_list_height_is_capped(self):
        """条目多时封顶并允许内部滚动，避免卡片无限长。"""
        from mimonitor_toolbox import pages as pages_module
        from mimonitor_toolbox import main_window as mw

        window = self._app()
        widget = window.tray_enabled_list
        many = ["picture_mode", "local_dimming", "backlight", "color_space",
                "color_temp", "response_time", "freesync", "input_source",
                "black_level", "contrast"]

        with mock.patch.object(mw, "load_settings", return_value={"tray_items": many}):
            window._tray_sync_enabled()

        self.assertEqual(widget.height(), pages_module.TRAY_VISIBLE_ROWS * 38)
        self.assertNotEqual(
            widget.verticalScrollBarPolicy(), Qt.ScrollBarPolicy.ScrollBarAlwaysOff
        )
        self._close(window)


class PresetAndTaskPageTests(TrayTestBase):
    """预设模式页与自动任务页。

    pages.py 自己也 import 了 load_settings（预设列表要读它），所以这里除了
    基类的 `_settings_patches`，还要单独 patch pages 模块的读写。
    """

    def _window(self, settings):
        from mimonitor_toolbox import display_features as display_module
        from mimonitor_toolbox import pages as pages_module
        from mimonitor_toolbox.main_window import App

        # message_signal 在 __init__ 里连到 _show_message_box，那是个**模态框** ——
        # 校验失败的分支会把它弹出来把测试挂死。在构造时就打桩：信号连的是当时的
        # 那个对象，之后一直是它，所以构造期打桩就够了。
        with mock.patch.object(App, "_show_message_box"):
            window = self._app()
        # 三个模块都读配置：pages 建卡片、display_features 判断「有没有快照」、
        # main_window 管生命周期。漏掉任何一个，那条路径就会去读临时配置，
        # 测试里看到的状态和 settings 对不上。
        patches = [
            mock.patch.object(pages_module, "load_settings",
                              side_effect=lambda: dict(settings)),
            mock.patch.object(pages_module, "update_settings",
                              side_effect=settings.update),
            mock.patch.object(display_module, "load_settings",
                              side_effect=lambda: dict(settings)),
            mock.patch.object(display_module, "update_settings",
                              side_effect=settings.update),
        ]
        for patch in patches:
            patch.start()
            self.addCleanup(patch.stop)
        # addCleanup 是后进先出：先关窗口，再撤 patch
        self.addCleanup(self._close, window)
        window._preset_sync()
        return window

    @staticmethod
    def _run_inline(label, operation, on_success=None, on_failure=None):
        operation()
        if on_success:
            on_success()

    # ── 页面挂载 ──

    def test_both_pages_have_their_own_routes(self):
        window = self._window({})
        self.assertEqual(window.preset_page.objectName(), "presetPage")
        self.assertEqual(window.auto_task_page.objectName(), "autoTaskPage")

    def _cards(self, window):
        """按顺序取出卡片网格里的控件。"""
        flow = window.preset_flow_host.flow()
        return [flow.itemAt(i).widget() for i in range(flow.count())]

    @staticmethod
    def _texts(card):
        """卡片上所有文字。名字是 BodyLabel、说明是 CaptionLabel，都算 QLabel。"""
        return [w.text() for w in card.findChildren(QLabel)]

    def _card_id(self, window, preset_id):
        for card in self._cards(window):
            if isinstance(card, PresetCard) and card.preset_id == preset_id:
                return card
        self.fail(f"没找到 id 为 {preset_id} 的卡片")

    def test_cards_live_on_the_preset_page(self):
        settings = {"presets": [{"id": "p1", "name": "A", "values": {}}]}
        window = self._window(settings)
        for card in self._cards(window):
            self.assertTrue(window.preset_page.isAncestorOf(card))
            self.assertFalse(window.auto_task_page.isAncestorOf(card))

    # ── 卡片网格 ──

    def test_grid_is_baseline_then_presets_then_add_card(self):
        settings = {"presets": [
            {"id": "p1", "name": "看电影", "values": {}},
            {"id": "p2", "name": "打游戏", "values": {}},
        ]}
        window = self._window(settings)
        cards = self._cards(window)
        self.assertEqual(len(cards), 4)                      # 无预设 + 2 + 添加
        self.assertIsInstance(cards[0], PresetCard)
        self.assertEqual(cards[0].preset_id, BASELINE_PRESET_ID)
        self.assertEqual([c.preset_id for c in cards[1:3]], ["p1", "p2"])
        self.assertIsInstance(cards[3], AddPresetCard)

    def test_empty_state_shows_baseline_and_add_card(self):
        """没有预设时也要有无预设卡和 + 卡。"""
        window = self._window({})
        cards = self._cards(window)
        self.assertEqual(len(cards), 2)
        self.assertEqual(cards[0].preset_id, BASELINE_PRESET_ID)
        self.assertIsInstance(cards[1], AddPresetCard)

    def test_preset_card_shows_name_and_value_count(self):
        settings = {"presets": [{"id": "p1", "name": "看电影",
                                 "values": {"picture_mode": 9, "picture_contrast": 70}}]}
        window = self._window(settings)
        card = self._card_id(window, "p1")
        texts = self._texts(card)
        self.assertIn("看电影", texts)
        self.assertTrue(any("2 项" in t for t in texts))

    def test_preset_card_emits_apply_and_options(self):
        settings = {"presets": [{"id": "p1", "name": "A", "values": {}}]}
        window = self._window(settings)
        applied, opted = [], []
        window._preset_apply = lambda pid: applied.append(pid)
        window._preset_options = lambda pid: opted.append(pid)
        # 重新建卡以接上新的回调
        window._preset_sync()
        card = self._card_id(window, "p1")
        btn_texts = [b.text() for b in card.findChildren(PushButton)]
        self.assertIn("选项", btn_texts)
        self.assertNotIn("编辑", btn_texts)
        card.apply_requested.emit("p1")
        card.options_requested.emit("p1")
        self.assertEqual(applied, ["p1"])
        self.assertEqual(opted, ["p1"])

    # ── 无预设卡 ──

    def test_baseline_apply_disabled_without_snapshot(self):
        window = self._window({})
        self.assertFalse(self._apply_button(window, BASELINE_PRESET_ID).isEnabled())
        card = self._card_id(window, BASELINE_PRESET_ID)
        self.assertTrue(any("不使用任何预设" in t for t in self._texts(card)))

    def test_baseline_apply_enabled_when_a_preset_is_in_use(self):
        """正在用某个预设时，无预设那张才可点（点它 = 退回去）。"""
        settings = {"active_preset_id": "p1",
                    "preset_snapshot": {"source": "看电影",
                                        "values": {"picture_mode": 9},
                                        "at": "2026-09-22 20:00:00"},
                    "presets": [{"id": "p1", "name": "测试", "values": {}}]}
        window = self._window(settings)
        card = self._card_id(window, BASELINE_PRESET_ID)
        self.assertTrue(self._apply_button(window, BASELINE_PRESET_ID).isEnabled())
        # 卡片只说状态，动作说明在 tooltip 里
        self.assertIn("不使用任何预设", self._texts(card))
        self.assertIn("看电影", card.toolTip())

    def test_baseline_apply_restores_the_snapshot(self):
        # 得先有个预设正在用，无预设那张才可点（点它 = 退回去）
        settings = {"active_preset_id": "p1",
                    "preset_snapshot": {"source": "看电影",
                                        "values": {"picture_mode": 9}},
                    "presets": [{"id": "p1", "name": "测试", "values": {}}]}
        window = self._window(settings)
        restored = []
        with mock.patch.object(window, "restore_preset_snapshot",
                               side_effect=lambda: restored.append(True)):
            self._card_id(window, BASELINE_PRESET_ID).findChild(
                PrimaryPushButton).click()
        self.assertEqual(restored, [True])

    # ── 新建 / 编辑 ──

    def test_add_card_prompts_for_a_name_then_creates_the_preset(self):
        """新建必须在命名后立刻完成 —— 没有保存按钮，之后靠自动保存续写。"""
        from mimonitor_toolbox import pages as pages_module

        window = self._window({})
        created = []
        with mock.patch.object(pages_module, "PresetNameDialog") as dialog, \
                mock.patch.object(window, "create_preset_from_current",
                                  side_effect=created.append):
            dialog.return_value.exec.return_value = True
            dialog.return_value.preset_name.return_value = "我的预设"
            self._cards(window)[-1].clicked.emit()
        self.assertEqual(created, ["我的预设"])

    def test_add_card_cancelled_creates_nothing(self):
        from mimonitor_toolbox import pages as pages_module

        window = self._window({})
        created = []
        with mock.patch.object(pages_module, "PresetNameDialog") as dialog, \
                mock.patch.object(window, "create_preset_from_current",
                                  side_effect=created.append):
            dialog.return_value.exec.return_value = False      # 取消
            self._cards(window)[-1].clicked.emit()
        self.assertEqual(created, [])

    def test_options_button_opens_dialog_and_updates_preset_options(self):
        from mimonitor_toolbox import pages as pages_module

        settings = {"presets": [{"id": "p1", "name": "A", "values": {}}]}
        window = self._window(settings)
        saved = []
        opts = {"picture": True, "display_sync": False, "game_tools": True, "screen_light": False, "audio": True}
        with mock.patch.object(pages_module, "PresetOptionsDialog") as dialog, \
                mock.patch.object(
                    window,
                    "update_preset_options",
                    side_effect=lambda pid, o: saved.append((pid, o)),
                ):
            dialog.return_value.exec.return_value = True
            dialog.return_value.options.return_value = opts
            self._card_id(window, "p1").options_requested.emit("p1")
        dialog.assert_called_once_with("A", None, window)
        self.assertEqual(saved, [("p1", opts)])

        # 取消时不调用 update_preset_options，且仍释放对话框
        saved.clear()
        with mock.patch.object(pages_module, "PresetOptionsDialog") as dialog_cancel, \
                mock.patch.object(window, "update_preset_options") as upd_cancel:
            dialog_cancel.return_value.exec.return_value = False
            self._card_id(window, "p1").options_requested.emit("p1")
        upd_cancel.assert_not_called()
        dialog_cancel.return_value.deleteLater.assert_called_once()

    def test_preset_options_dialog_and_merged_notice_behavior(self):
        from mimonitor_toolbox import main_window as main_window_module, widgets

        parent = self._window({})
        dlg = widgets.PresetOptionsDialog("测试", None, parent)
        self.assertIn("屏幕灯", [lbl.text() for lbl in dlg.findChildren(widgets.BodyLabel)])
        self.assertFalse(hasattr(dlg, "hdr_mode_combo"))
        self.assertTrue(dlg.yesButton.isEnabled())
        for sw in dlg._switches.values():
            sw.setChecked(False)
        self.assertFalse(dlg.yesButton.isEnabled())
        self.assertFalse(dlg.validate())
        dlg.deleteLater()

        notice = widgets.PresetEditMergedNoticeDialog(parent)
        self.assertEqual(notice.titleLabel.text(), "预设交互更新提示")
        self.assertIn("编辑", notice.bodyLabel.text())
        self.assertEqual(notice.chk_never_show.text(), "不再提示")
        self.assertFalse(notice.never_show_checked())
        notice.deleteLater()

        # 未勾「不再提示」时不写入配置，下次启动仍会弹出；勾选后则永久抑制
        class NoticeHost:
            _cleanup_done = False
            _preset_notice_shown_this_session = False

            def isVisible(self):
                return True

        fake_settings = {"never_show_preset_edit_merged_notice": False}
        writes = []
        with mock.patch.object(main_window_module, "load_settings", side_effect=lambda: dict(fake_settings)), \
                mock.patch.object(main_window_module, "update_settings",
                                  side_effect=lambda patch: writes.append(patch) or fake_settings.update(patch)), \
                mock.patch.object(main_window_module, "PresetEditMergedNoticeDialog") as mock_dlg:
            host = NoticeHost()
            mock_dlg.return_value.exec.return_value = True
            mock_dlg.return_value.never_show_checked.return_value = False
            main_window_module.App._maybe_show_preset_edit_merged_notice(host)
            self.assertEqual(writes, [])

            host2 = NoticeHost()
            mock_dlg.return_value.never_show_checked.return_value = True
            main_window_module.App._maybe_show_preset_edit_merged_notice(host2)
            self.assertEqual(writes, [{"never_show_preset_edit_merged_notice": True}])

            host3 = NoticeHost()
            mock_dlg.reset_mock()
            main_window_module.App._maybe_show_preset_edit_merged_notice(host3)
            mock_dlg.assert_not_called()

        # 仅切换至预设页时排程提示，连接页等其它页面不弹
        from mimonitor_toolbox import device_features

        scheduled = []

        class NavHost(device_features.DeviceFeaturesMixin):
            _PAGES_NEED_CONNECTION = ()
            _page_data_keys = {}
            _page_loaded = set()
            _page_loading = set()
            _preset_notice_shown_this_session = False
            home_w = SimpleNamespace(objectName=lambda: "homePage")
            preset_w = SimpleNamespace(objectName=lambda: "presetPage")
            stackedWidget = SimpleNamespace(
                widget=lambda i: NavHost.home_w if i == 0 else NavHost.preset_w,
                count=lambda: 2,
            )

            def _stop_source_polling(self):
                pass

            def _maybe_show_preset_edit_merged_notice(self):
                pass

        nav = NavHost()
        with mock.patch.object(device_features.QTimer, "singleShot", side_effect=lambda ms, fn: scheduled.append(ms)):
            nav._on_page_changed(0)
            self.assertEqual(scheduled, [])
            nav._on_page_changed(1)
            self.assertEqual(scheduled, [150])

        # 「在托盘显示」应紧接在「x 项设置」下方，stretch 放在它与底部按钮之间
        window2 = self._window({"presets": [{"id": "p1", "name": "A", "values": {}}]})
        card = self._card_id(window2, "p1")
        vlayout = card.layout()
        # 索引: 0=top, 1=caption, 2=spacing, 3=tray_row, 4=stretch(spacerItem), 5=button_row
        self.assertIsNotNone(vlayout.itemAt(4).spacerItem())
        self.assertIsNotNone(vlayout.itemAt(3).layout())
        self.assertIsNotNone(vlayout.itemAt(5).layout())

    # ── 右键菜单：重命名 / 删除 ──

    def test_rename_updates_the_name(self):
        from mimonitor_toolbox import pages as pages_module

        settings = {"presets": [{"id": "p1", "name": "旧名", "values": {}}]}
        window = self._window(settings)
        with mock.patch.object(pages_module, "PresetNameDialog") as dialog:
            dialog.return_value.exec.return_value = True
            dialog.return_value.preset_name.return_value = "新名"
            window._preset_rename("p1")
        self.assertEqual(settings["presets"][0]["name"], "新名")

    def test_rename_to_duplicate_gets_a_suffix(self):
        from mimonitor_toolbox import pages as pages_module

        settings = {"presets": [{"id": "p1", "name": "重名", "values": {}},
                                {"id": "p2", "name": "别的", "values": {}}]}
        window = self._window(settings)
        with mock.patch.object(pages_module, "PresetNameDialog") as dialog:
            dialog.return_value.exec.return_value = True
            dialog.return_value.preset_name.return_value = "重名"
            window._preset_rename("p2")
        self.assertEqual(settings["presets"][1]["name"], "重名 (2)")

    def test_delete_removes_the_preset(self):
        from mimonitor_toolbox import pages as pages_module

        settings = {"presets": [{"id": "p1", "name": "A", "values": {}}]}
        window = self._window(settings)
        with mock.patch.object(pages_module, "MessageBox") as box:
            box.return_value.exec.return_value = True
            window._preset_delete("p1")
        self.assertEqual(settings["presets"], [])
        self.assertEqual(len(self._cards(window)), 2)        # 无预设 + 添加

    def test_deleting_active_preset_returns_to_baseline(self):
        """删当前预设：立即解禁两个「记忆」，但不能丢掉「退回无预设」的撤销点。

        删预设不会改设备，此刻设备还停在被删预设的那套值上；快照是"套预设之前"
        那份值，是用户唯一的退路，所以必须留着。
        """
        from mimonitor_toolbox import pages as pages_module

        settings = {"presets": [{"id": "p1", "name": "A", "values": {}}],
                    "active_preset_id": "p1",
                    "preset_snapshot": {"source": "A", "values": {"picture_mode": 9}}}
        window = self._window(settings)
        applied = []

        def fake_apply(values, label, before_apply=None, on_finished=None, quiet=False):
            applied.append(values)
            if on_finished is not None:
                on_finished(True)

        window._apply_picture_values = fake_apply
        with mock.patch.object(pages_module, "MessageBox") as box:
            box.return_value.exec.return_value = True
            window._preset_delete("p1")
        self.assertIsNone(settings["active_preset_id"])
        self.assertTrue(window.chk_hdr_local_dimming_memory.isEnabled())
        self.assertTrue(window.has_preset_snapshot())
        window._preset_restore_baseline()
        self.assertEqual(applied, [{"picture_mode": 9}])

    def test_deleting_active_preset_while_connected_warns_and_auto_restores_snapshot(self):
        from mimonitor_toolbox import pages as pages_module

        settings = {
            "presets": [
                {"id": "p1", "name": "当前", "values": {"picture_mode": 10}},
                {"id": "p2", "name": "其他", "values": {"picture_mode": 9}},
            ],
            "active_preset_id": "p1",
            "preset_snapshot": {
                "source": "当前",
                "values": {"picture_mode": 14, "picture_backlight": 45, "volume_music_speaker": 30},
                "hdr_values": {"picture_mode": 18, "picture_backlight": 96},
            },
            "auto_tasks": [{"id": "t1", "start": "08:00", "end": "10:00", "preset_id": "p1"}],
        }
        window = self._window(settings)
        window.adb_connected = True
        window._hdr_windows_state = True
        applied = []

        def fake_apply(values, label, before_apply=None, on_finished=None, quiet=False, is_hdr=None):
            applied.append((dict(values), label, is_hdr))
            if on_finished is not None:
                on_finished(True)

        window._apply_picture_values = fake_apply

        # 1) 删除非当前预设：弹窗不含自动恢复提示，确认后不回滚、保持当前激活预设与指示条
        with mock.patch.object(pages_module, "MessageBox") as box_inactive:
            box_inactive.return_value.exec.return_value = True
            window._preset_delete("p2")
        self.assertNotIn("自动恢复为「无预设」", box_inactive.call_args.args[1])
        self.assertEqual(settings["active_preset_id"], "p1")
        self.assertEqual(applied, [])

        # 2) 取消删除当前激活预设：保留预设，不触发回滚
        with mock.patch.object(pages_module, "MessageBox") as box_cancel:
            box_cancel.return_value.exec.return_value = False
            window._preset_delete("p1")
        prompt = box_cancel.call_args.args[1]
        self.assertIn("该预设当前正在使用，删除后将自动恢复为「无预设」状态。", prompt)
        self.assertIn("自动任务", prompt)
        self.assertEqual(len(settings["presets"]), 1)
        self.assertEqual(settings["active_preset_id"], "p1")
        self.assertEqual(applied, [])

        # 3) 确认删除当前激活预设：删除、清 active、隐藏顶部指示条，并自动按当前 HDR 态回滚快照
        with mock.patch.object(pages_module, "MessageBox") as box_confirm:
            box_confirm.return_value.exec.return_value = True
            window._preset_delete("p1")
        self.assertEqual(settings["presets"], [])
        self.assertIsNone(settings["active_preset_id"])
        self.assertTrue(window._preset_banner.isHidden())
        self.assertEqual(len(applied), 1)
        self.assertEqual(applied[0][0]["picture_mode"], 18)
        self.assertEqual(applied[0][0]["picture_backlight"], 96)
        self.assertEqual(applied[0][0]["volume_music_speaker"], 30)
        self.assertEqual(applied[0][1], "恢复为「无预设」")
        self.assertIs(applied[0][2], True)

        # 4) 无快照时删除当前激活预设：弹窗不含自动恢复提示，不回滚也不崩溃
        settings_nosnap = {
            "presets": [{"id": "p3", "name": "无快照", "values": {"picture_mode": 10}}],
            "active_preset_id": "p3",
            "preset_snapshot": None,
        }
        window_nosnap = self._window(settings_nosnap)
        window_nosnap.adb_connected = True
        with mock.patch.object(pages_module, "MessageBox") as box_nosnap, \
                mock.patch.object(window_nosnap, "restore_preset_snapshot") as restore_mock:
            box_nosnap.return_value.exec.return_value = True
            window_nosnap._preset_delete("p3")
        self.assertNotIn("自动恢复为「无预设」", box_nosnap.call_args.args[1])
        restore_mock.assert_not_called()
        self.assertEqual(settings_nosnap["presets"], [])
        self.assertIsNone(settings_nosnap["active_preset_id"])

    def test_cancelled_delete_keeps_the_preset(self):
        from mimonitor_toolbox import pages as pages_module

        settings = {"presets": [{"id": "p1", "name": "A", "values": {}}]}
        window = self._window(settings)
        with mock.patch.object(pages_module, "MessageBox") as box:
            box.return_value.exec.return_value = False
            window._preset_delete("p1")
        self.assertEqual(len(settings["presets"]), 1)

    def test_delete_warns_about_referencing_tasks(self):
        from mimonitor_toolbox import pages as pages_module

        settings = {
            "presets": [{"id": "p1", "name": "A", "values": {}}],
            "auto_tasks": [{"id": "t1", "start": "08:00", "end": "10:00", "preset_id": "p1"}],
        }
        window = self._window(settings)
        with mock.patch.object(pages_module, "MessageBox") as box:
            box.return_value.exec.return_value = False
            window._preset_delete("p1")
        self.assertIn("自动任务", box.call_args.args[1])

    # ── 自动任务：卡片即列表 ──

    def _apply_button(self, window, preset_id):
        return self._card_id(window, preset_id).findChild(PrimaryPushButton)

    def _task_cards(self, window):
        layout = window.auto_task_cards_layout
        widgets = [layout.itemAt(i).widget() for i in range(layout.count())]
        return [w for w in widgets if isinstance(w, AutoTaskCard)]

    def _task_card(self, window, task_id):
        for card in self._task_cards(window):
            if card.task_id == task_id:
                return card
        self.fail(f"没找到 id 为 {task_id} 的任务卡片")

    def test_one_card_per_task_plus_the_add_card(self):
        settings = {"presets": [{"id": "p1", "name": "A", "values": {}}],
                    "auto_tasks": [
                        {"id": "t1", "start": "08:00", "end": "10:00", "preset_id": "p1"},
                        {"id": "t2", "start": "20:00", "end": "22:00", "preset_id": "p1"},
                    ]}
        window = self._window(settings)
        self.assertEqual([c.task_id for c in self._task_cards(window)], ["t1", "t2"])
        layout = window.auto_task_cards_layout
        last = layout.itemAt(layout.count() - 1).widget()
        self.assertIsInstance(last, AddTaskCard)

    def test_no_separate_task_list_widget_exists(self):
        """卡片本身就是列表。"""
        window = self._window({})
        self.assertFalse(hasattr(window, "auto_task_list"))

    def test_card_shows_the_referenced_preset(self):
        settings = {"presets": [{"id": "p1", "name": "看电影", "values": {}}],
                    "auto_tasks": [{"id": "t1", "start": "20:00", "end": "22:00",
                                    "preset_id": "p1"}]}
        window = self._window(settings)
        card = self._task_card(window, "t1")
        self.assertEqual(card.start_button.text(), "20:00")
        self.assertEqual(card.end_button.text(), "22:00")
        self.assertEqual(card.preset_combo.currentText(), "看电影")

    def test_card_flags_a_deleted_preset(self):
        settings = {"presets": [],
                    "auto_tasks": [{"id": "t1", "start": "08:00", "end": "10:00",
                                    "preset_id": "gone"}]}
        window = self._window(settings)
        self.assertIn("已不存在", self._task_card(window, "t1").preset_combo.currentText())

    def test_baseline_is_always_the_first_preset_option(self):
        settings = {"presets": [{"id": "p1", "name": "A", "values": {}}],
                    "auto_tasks": [{"id": "t1", "start": "08:00", "end": "10:00",
                                    "preset_id": "p1"}]}
        window = self._window(settings)
        combo = self._task_card(window, "t1").preset_combo
        self.assertEqual(combo.itemText(0), "无预设")
        self.assertEqual(combo.itemData(0), BASELINE_PRESET_ID)

    def test_baseline_can_be_chosen_even_with_no_presets(self):
        """没有预设时也能建任务 —— 只是「无预设」这一个选项。"""
        settings = {"presets": [],
                    "auto_tasks": [{"id": "t1", "start": "08:00", "end": "10:00",
                                    "preset_id": BASELINE_PRESET_ID}]}
        window = self._window(settings)
        combo = self._task_card(window, "t1").preset_combo
        self.assertEqual(combo.currentData(), BASELINE_PRESET_ID)

    # ── 新增 / 编辑 / 保存 / 删除 ──

    def test_add_creates_a_task_and_enters_edit_mode(self):
        settings = {"presets": [{"id": "p1", "name": "A", "values": {}}]}
        window = self._window(settings)
        self._task_cards(window)                      # 触发一次同步
        window._auto_task_add()

        tasks = settings["auto_tasks"]
        self.assertEqual(len(tasks), 1)
        self.assertIsNone(tasks[0]["snapshot"])
        self.assertEqual(tasks[0]["preset_id"], "p1")
        card = self._task_card(window, tasks[0]["id"])
        self.assertTrue(card.is_editing(), "新建的那条该直接进编辑态")
        self.assertEqual(card.action_button.text(), "保存")

    def test_add_falls_back_to_baseline_when_no_presets(self):
        settings = {}
        window = self._window(settings)
        window._auto_task_add()
        self.assertEqual(settings["auto_tasks"][0]["preset_id"], BASELINE_PRESET_ID)

    def test_card_starts_read_only_and_edit_unlocks_it(self):
        settings = {"presets": [{"id": "p1", "name": "A", "values": {}}],
                    "auto_tasks": [{"id": "t1", "start": "08:00", "end": "10:00",
                                    "preset_id": "p1"}]}
        window = self._window(settings)
        card = self._task_card(window, "t1")
        self.assertFalse(card.is_editing())
        self.assertFalse(card.start_button.isEnabled())
        self.assertEqual(card.action_button.text(), "编辑")

        card.action_button.click()                    # 编辑
        self.assertTrue(card.is_editing())
        self.assertTrue(card.start_button.isEnabled())
        self.assertEqual(card.action_button.text(), "保存")

    def test_saving_writes_the_row_values(self):
        settings = {"presets": [{"id": "p1", "name": "A", "values": {}},
                                {"id": "p2", "name": "B", "values": {}}],
                    "auto_tasks": [{"id": "t1", "start": "08:00", "end": "10:00",
                                    "preset_id": "p1"}]}
        window = self._window(settings)
        card = self._task_card(window, "t1")
        card.action_button.click()                          # 编辑
        card.set_time("start", QTime(9, 30))
        card.preset_combo.setCurrentIndex(card.preset_combo.findData("p2"))
        card.action_button.click()                          # 保存

        task = settings["auto_tasks"][0]
        self.assertEqual(task["start"], "09:30")
        self.assertEqual(task["preset_id"], "p2")
        self.assertIsNone(window._auto_task_editing_id)
        # 保存后回到只读态，卡片也重建过
        self.assertEqual(self._task_card(window, "t1").action_button.text(), "编辑")

    def test_card_values_track_the_picked_time_not_the_label(self):
        """真值在卡片的 QTime 上，按钮文字只是显示，不该反过来当数据源。"""
        settings = {"presets": [{"id": "p1", "name": "A", "values": {}}],
                    "auto_tasks": [{"id": "t1", "start": "08:00", "end": "10:00",
                                    "preset_id": "p1"}]}
        window = self._window(settings)
        card = self._task_card(window, "t1")
        card.set_time("start", QTime(7, 15))
        self.assertEqual(card.values()["start"], "07:15")
        self.assertEqual(card.start_button.text(), "07:15")

    def test_saving_rejects_equal_start_and_end(self):
        settings = {"presets": [{"id": "p1", "name": "A", "values": {}}],
                    "auto_tasks": [{"id": "t1", "start": "08:00", "end": "10:00",
                                    "preset_id": "p1"}]}
        window = self._window(settings)
        warnings = []
        window.message_signal.connect(lambda *args: warnings.append(args))
        window._auto_task_save("t1", {"start": "09:00", "end": "09:00", "preset_id": "p1"})
        self.assertTrue(warnings)
        self.assertEqual(settings["auto_tasks"][0]["start"], "08:00")

    def test_saving_does_not_append_a_new_task(self):
        settings = {"presets": [{"id": "p1", "name": "A", "values": {}}],
                    "auto_tasks": [{"id": "t1", "start": "08:00", "end": "10:00",
                                    "preset_id": "p1"}]}
        window = self._window(settings)
        window._auto_task_save("t1", {"start": "07:00", "end": "09:00", "preset_id": "p1"})
        self.assertEqual(len(settings["auto_tasks"]), 1)

    def test_overlapping_tasks_are_allowed(self):
        """重叠不做保存期拦截 —— 由调度器按「靠下者生效」决定谁赢。"""
        settings = {"presets": [{"id": "p1", "name": "A", "values": {}}]}
        window = self._window(settings)
        window._auto_task_add()
        window._auto_task_add()
        self.assertEqual(len(settings["auto_tasks"]), 2)

    def test_deleting_a_task_removes_only_that_one(self):
        from mimonitor_toolbox import pages as pages_module

        settings = {"presets": [{"id": "p1", "name": "A", "values": {}}],
                    "auto_tasks": [
                        {"id": "t1", "start": "08:00", "end": "10:00", "preset_id": "p1"},
                        {"id": "t2", "start": "20:00", "end": "22:00", "preset_id": "p1"},
                    ]}
        window = self._window(settings)
        with mock.patch.object(pages_module, "MessageBox") as box:
            box.return_value.exec.return_value = True
            window._auto_task_delete("t1")
        self.assertEqual([t["id"] for t in settings["auto_tasks"]], ["t2"])
        self.assertEqual([c.task_id for c in self._task_cards(window)], ["t2"])

    def test_cancelled_delete_keeps_the_task(self):
        from mimonitor_toolbox import pages as pages_module

        settings = {"presets": [{"id": "p1", "name": "A", "values": {}}],
                    "auto_tasks": [{"id": "t1", "start": "08:00", "end": "10:00",
                                    "preset_id": "p1"}]}
        window = self._window(settings)
        with mock.patch.object(pages_module, "MessageBox") as box:
            box.return_value.exec.return_value = False
            window._auto_task_delete("t1")
        self.assertEqual(len(settings["auto_tasks"]), 1)

    def test_repeated_sync_does_not_stack_stale_task_cards(self):
        """和预设卡片同一个坑：摘出布局不等于销毁。"""
        settings = {"presets": [{"id": "p1", "name": "A", "values": {}}],
                    "auto_tasks": [{"id": "t1", "start": "08:00", "end": "10:00",
                                    "preset_id": "p1"}]}
        window = self._window(settings)
        for _ in range(4):
            window._auto_task_sync()
        alive = [w for w in window.auto_task_cards_host.findChildren(QWidget)
                 if isinstance(w, (AutoTaskCard, AddTaskCard))]
        self.assertEqual(len(alive), window.auto_task_cards_layout.count())
        self.assertEqual(len(alive), 2)               # 1 条任务 + 添加卡


    # ── 卡片右上角的图标按钮 ──

    def test_card_icon_buttons_trigger_rename_and_delete(self):
        """重命名/删除做成右上角的图标按钮，不是右键菜单 —— 右键没有可发现性。"""
        settings = {"presets": [{"id": "p1", "name": "A", "values": {}}]}
        window = self._window(settings)
        renamed, deleted = [], []
        window._preset_rename = lambda pid: renamed.append(pid)
        window._preset_delete = lambda pid: deleted.append(pid)
        window._preset_sync()          # 重建卡片以接上新的回调

        buttons = {b.toolTip(): b for b in
                   self._card_id(window, "p1").findChildren(TransparentToolButton)}
        self.assertEqual(sorted(buttons), ["删除", "重命名"])
        buttons["重命名"].click()
        buttons["删除"].click()
        self.assertEqual(renamed, ["p1"])
        self.assertEqual(deleted, ["p1"])

    def test_baseline_card_has_no_rename_or_delete_buttons(self):
        """「无预设」不是真预设，没有可改名/可删的东西。"""
        window = self._window({})
        card = self._card_id(window, BASELINE_PRESET_ID)
        self.assertEqual(card.findChildren(TransparentToolButton), [])

    def test_active_state_is_the_button_label_not_a_corner_badge(self):
        """「已应用」靠「应用」按钮置灰改写来表达，不另画角标。"""
        settings = {"active_preset_id": "p2",
                    "presets": [{"id": "p1", "name": "A", "values": {}},
                                {"id": "p2", "name": "B", "values": {}}]}
        window = self._window(settings)
        for card in self._cards(window):
            if hasattr(card, "findChildren"):
                self.assertNotIn("已应用", self._texts(card)[1:],
                                 "除了应用按钮，卡片上不该再出现「已应用」字样")

    def test_tray_toggle_enforces_limit_of_four_and_cleans_up_on_delete(self):
        settings = {
            "presets": [
                {"id": f"p{i}", "name": f"预设{i}", "values": {}} for i in range(1, 6)
            ],
            "tray_presets": [BASELINE_PRESET_ID, "p1", "p2", "p3"],
        }
        window = self._window(settings)

        # 已满 4 项：已勾选的可操作，第 5 张未勾选卡应禁用开关并给出限制提示
        self.assertTrue(self._card_id(window, "p1").tray_switch.isChecked())
        self.assertTrue(self._card_id(window, "p1").tray_switch.isEnabled())
        p4_card = self._card_id(window, "p4")
        self.assertFalse(p4_card.tray_switch.isChecked())
        self.assertFalse(p4_card.tray_switch.isEnabled())
        self.assertIn("最多添加 4 个", p4_card.tray_switch.toolTip())

        # 取消其中一项后，第 5 张释放可点并可加入托盘
        window._preset_toggle_tray("p2", False)
        self.assertEqual(settings["tray_presets"], [BASELINE_PRESET_ID, "p1", "p3"])
        self.assertTrue(self._card_id(window, "p4").tray_switch.isEnabled())

        window._preset_toggle_tray("p4", True)
        self.assertEqual(settings["tray_presets"], [BASELINE_PRESET_ID, "p1", "p3", "p4"])

        # 删除预设时同步从 tray_presets 中剔除
        from mimonitor_toolbox import pages as pages_module
        with mock.patch.object(pages_module, "MessageBox") as box:
            box.return_value.exec.return_value = True
            window._preset_delete("p1")
        self.assertEqual(settings["tray_presets"], [BASELINE_PRESET_ID, "p3", "p4"])


class MemcPageIntegrationTests(TrayTestBase):
    def test_picture_page_and_hotkey_page_include_memc(self):
        from mimonitor_toolbox.core import MEMC_SETTINGS_KEY

        window = self._app()
        try:
            self.assertIn(MEMC_SETTINGS_KEY, window.state_buttons)
            self.assertEqual(sorted(window.state_buttons[MEMC_SETTINGS_KEY].keys()), [0, 1, 2, 3])
            self.assertIn("memc_cycle", window.hotkey_combos)
            picture_texts = " ".join(
                lbl.text() for lbl in window.picture_page.findChildren(QWidget)
                if callable(getattr(lbl, "text", None))
            )
            self.assertIn("仅支持电影/游戏等非标准模式", picture_texts)

            # 运动补偿卡片应位于画面设置页面最底部（在「色域」之后）
            container_layout = window.picture_page.widget().layout()
            section_titles = []
            for idx in range(container_layout.count()):
                widget = container_layout.itemAt(idx).widget()
                if widget is None:
                    continue
                labels = [
                    child.text() for child in widget.findChildren(QWidget)
                    if callable(getattr(child, "text", None)) and child.text() in ("色域", "运动补偿")
                ]
                if labels:
                    section_titles.append(labels[0])
            self.assertEqual(section_titles, ["色域", "运动补偿"])
        finally:
            self._close(window)


class ConnectionModeUiTests(TrayTestBase):
    """主页连接状态旁边的连接模式按钮、弹窗选择与配置持久化。"""

    def test_home_page_has_connection_mode_button_next_to_status_label(self):
        settings = {"connection_mode": "adb"}
        p1, p2 = self._settings_patches(settings)
        with p1, p2:
            window = self._app()
        try:
            self.assertTrue(hasattr(window, "conn_mode_btn"))
            self.assertTrue(hasattr(window, "status_label"))
            self.assertEqual(window.conn_mode_btn.text(), "连接模式: 兼容模式 (ADB)")
            self.assertEqual(window.adb.connection_mode, "adb")
            row_layout = window.status_label.parentWidget().layout()
            self.assertIsNotNone(row_layout)
        finally:
            self._close(window)

    def test_connection_mode_dialog_selection_and_toggle(self):
        from PyQt6.QtWidgets import QWidget
        from mimonitor_toolbox.widgets import ConnectionModeDialog

        parent = QWidget()
        dialog = ConnectionModeDialog("adb", parent)
        try:
            self.assertEqual(dialog.selected_mode(), "adb")
            dialog.select_mode("daemon")
            self.assertEqual(dialog.selected_mode(), "daemon")
            dialog.select_mode("adb")
            self.assertEqual(dialog.selected_mode(), "adb")
        finally:
            dialog.deleteLater()
            parent.deleteLater()

    def test_open_connection_mode_dialog_switches_and_persists_mode(self):
        from mimonitor_toolbox import device_features, pages

        settings = {"connection_mode": "adb"}
        p1, p2 = self._settings_patches(settings)
        with p1, p2, \
                mock.patch.object(device_features, "update_settings", side_effect=settings.update), \
                mock.patch.object(pages, "update_settings", side_effect=settings.update):
            window = self._app()
            try:
                fake_dialog = mock.Mock()
                fake_dialog.exec.return_value = True
                fake_dialog.selected_mode.return_value = "daemon"
                with mock.patch.object(pages, "ConnectionModeDialog", return_value=fake_dialog):
                    window._open_connection_mode_dialog()

                self.assertEqual(settings["connection_mode"], "daemon")
                self.assertEqual(window.adb.connection_mode, "daemon")
                self.assertEqual(window.conn_mode_btn.text(), "连接模式: 混合加速 (Daemon)")

                fake_dialog2 = mock.Mock()
                fake_dialog2.exec.return_value = True
                fake_dialog2.selected_mode.return_value = "adb"
                with mock.patch.object(pages, "ConnectionModeDialog", return_value=fake_dialog2):
                    window._open_connection_mode_dialog()

                self.assertEqual(settings["connection_mode"], "adb")
                self.assertEqual(window.adb.connection_mode, "adb")
                self.assertEqual(window.conn_mode_btn.text(), "连接模式: 兼容模式 (ADB)")
            finally:
                self._close(window)

    def test_verbose_log_toggle_filters_ui_but_keeps_file_logging(self):
        import io
        from PyQt6.QtCore import Qt
        from mimonitor_toolbox import adb as adb_runtime, main_window as main_window_mod

        settings = {"verbose_log": False}
        p1, p2 = self._settings_patches(settings)
        with p1, p2, \
                mock.patch.object(main_window_mod, "update_settings", side_effect=settings.update), \
                mock.patch.object(main_window_mod, "load_settings", side_effect=lambda: dict(settings)):
            window = self._app()
            old_file = adb_runtime._log_file
            old_enabled = adb_runtime._log_to_file_enabled
            fake_file = io.StringIO()
            try:
                self.assertFalse(window.verbose_log_toggle.isChecked())
                adb_runtime._log_file = fake_file
                adb_runtime._log_to_file_enabled = True

                # 默认精简模式下，detail 日志只写文件、不进 UI
                window._on_detail_log("[00:00:01] 正在刷新「画面设置」数据...")
                self.assertNotIn("正在刷新「画面设置」数据...", window.log_widget.toPlainText())
                self.assertIn("正在刷新「画面设置」数据...", fake_file.getvalue())

                # 开启详细日志后，状态同步落盘且后续 detail 日志在 UI 显示
                window.verbose_log_toggle.setChecked(True)
                self.assertTrue(settings["verbose_log"])
                window._on_detail_log("[00:00:02] 「画面设置」数据刷新完成")
                self.assertIn("「画面设置」数据刷新完成", window.log_widget.toPlainText())
            finally:
                adb_runtime._log_file = old_file
                adb_runtime._log_to_file_enabled = old_enabled
                self._close(window)

    def test_log_widget_uses_qplaintextedit_and_appends_lines(self):
        from PyQt6.QtWidgets import QPlainTextEdit
        from mimonitor_toolbox import main_window as main_window_mod

        settings = {"verbose_log": True}
        p1, p2 = self._settings_patches(settings)
        with p1, p2:
            window = self._app()
            try:
                self.assertIsInstance(window.log_widget, QPlainTextEdit)
                main_window_mod._write_log_line(window, "[00:00:03] plain-text-check")
                self.assertIn("plain-text-check", window.log_widget.toPlainText())
            finally:
                self._close(window)

    def test_auto_task_options_deletes_dialog_on_accept_and_cancel(self):
        from mimonitor_toolbox import pages

        settings = {
            "presets": [{"id": "p1", "name": "工作", "values": {}}],
            "auto_tasks": [{"id": "t1", "start": "08:00", "end": "10:00", "preset_id": "p1"}],
        }
        p1, p2 = self._settings_patches(settings)
        with p1, p2, mock.patch.object(pages, "load_settings", side_effect=lambda: dict(settings)):
            window = self._app()
            try:
                cancel_dlg = mock.Mock()
                cancel_dlg.exec.return_value = 0
                with mock.patch.object(pages, "AutoTaskOptionsDialog", return_value=cancel_dlg):
                    window._auto_task_options("t1")
                cancel_dlg.deleteLater.assert_called_once()

                accept_dlg = mock.Mock()
                accept_dlg.exec.return_value = 1
                accept_dlg.options.return_value = {"restore_after": True}
                with mock.patch.object(pages, "AutoTaskOptionsDialog", return_value=accept_dlg):
                    window._auto_task_options("t1")
                accept_dlg.deleteLater.assert_called_once()
                self.assertEqual(settings["auto_tasks"][0]["options"], {"restore_after": True})
            finally:
                self._close(window)

    def test_auto_task_sync_defers_while_card_editing_and_resumes_when_done(self):
        from mimonitor_toolbox import pages

        settings = {
            "presets": [{"id": "p1", "name": "工作", "values": {}}],
            "auto_tasks": [{"id": "t1", "start": "08:00", "end": "10:00", "preset_id": "p1"}],
        }
        p1, p2 = self._settings_patches(settings)
        with p1, p2, mock.patch.object(pages, "load_settings", side_effect=lambda: dict(settings)):
            window = self._app()
            try:
                card = window._auto_task_cards[0]
                card.set_editing(True)
                window._auto_task_editing_changed("t1", True)
                settings["auto_tasks"][0]["end"] = "11:00"
                window._auto_task_sync()

                self.assertTrue(window._auto_task_sync_deferred)
                self.assertIs(window._auto_task_cards[0], card)

                card.set_editing(False)
                window._auto_task_editing_changed("t1", False)
                self.assertFalse(window._auto_task_sync_deferred)
                self.assertIsNot(window._auto_task_cards[0], card)
                self.assertEqual(window._auto_task_cards[0].end_button.text(), "11:00")
            finally:
                self._close(window)

    def test_preset_apply_does_not_schedule_redundant_3s_sync_timer(self):
        from mimonitor_toolbox import pages

        p1, p2 = self._settings_patches({})
        with p1, p2:
            window = self._app()
            try:
                with mock.patch.object(window, "apply_preset_by_id") as apply_mock, \
                        mock.patch.object(pages.QTimer, "singleShot") as singleshot_mock:
                    window._preset_apply("p1")
                apply_mock.assert_called_once_with("p1")
                for call in singleshot_mock.call_args_list:
                    self.assertNotEqual(call.args[0], 3000)
            finally:
                self._close(window)

    def test_hotkey_combos_replace_cycle_with_direct_input_sources(self):
        p1, p2 = self._settings_patches({})
        with p1, p2:
            window = self._app()
            try:
                self.assertNotIn("input_source_cycle", window.hotkey_combos)
                for action_id in (
                    "input_source_hdmi1",
                    "input_source_hdmi2",
                    "input_source_dp",
                    "input_source_usbc",
                ):
                    self.assertIn(action_id, window.hotkey_combos)
                # 托盘右键目录仍保留信号源子菜单
                self.assertIn("input_source", window._cycle_action_catalog())
            finally:
                self._close(window)

    def test_picture_sliders_backlight_min_is_one_and_visually_aligned(self):
        from mimonitor_toolbox import core

        p1, p2 = self._settings_patches({})
        with p1, p2:
            window = self._app()
            try:
                backlight_slider, _ = window.sliders["backlight"]
                self.assertEqual((backlight_slider.minimum(), backlight_slider.maximum()), (1, 100))
                self.assertEqual(core.ADJUSTABLE_HOTKEY_PARAMS["backlight"]["min"], 1)
                backlight_slider.setValue(0)
                self.assertEqual(backlight_slider.value(), 1)
                backlight_slider.resize(400, 22)
                self.assertEqual(backlight_slider._posToValue(QPoint(0, 11)), 1)

                # 视觉刻度 0..100：50 时背光手柄横向坐标与点击映射必须与 0..100 滑条一致
                slider_keys = ("backlight", "black_level", "contrast", "saturation", "hue", "sharpness")
                for key in slider_keys:
                    s, _ = window.sliders[key]
                    s.resize(400, 22)
                    s.setValue(49)
                    s.setValue(50)
                    s._adjustHandlePos()
                _qt_application.processEvents()

                expected_x = window.sliders["black_level"][0].handle.x()
                for key in slider_keys:
                    self.assertEqual(window.sliders[key][0].handle.x(), expected_x, key)
                self.assertEqual(
                    backlight_slider._posToValue(QPoint(200, 11)),
                    window.sliders["black_level"][0]._posToValue(QPoint(200, 11)),
                )
                from PyQt6.QtGui import QImage
                image = QImage(400, 22, QImage.Format.Format_ARGB32)
                backlight_slider.render(image)
                self.assertFalse(image.isNull())
            finally:
                self._close(window)


class ThemeSyncUiTests(TrayTestBase):
    """跟随系统模式下 Windows 深浅色切换同步与自定义控件防反色错乱回归测试。"""

    def setUp(self):
        super().setUp()
        # 前置用例在无主事件循环的 offscreen 进程里留下的 deleteLater 需先出队，
        # 避免全局刷新样式表遍历到数万个半回收控件触发 Windows 访问违例。
        _qt_application.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        _qt_application.processEvents()

    def test_auto_theme_tracks_system_dark_to_light_and_back(self):
        from qfluentwidgets import Theme, isDarkTheme, qconfig
        from mimonitor_toolbox import widgets

        p1, p2 = self._settings_patches({"theme": "auto"})
        with p1, p2:
            window = self._app()
            previous_mode = qconfig.themeMode.value
            try:
                with mock.patch("darkdetect.theme", return_value="Dark"):
                    widgets.apply_theme_mode("auto")
                self.assertEqual(qconfig.themeMode.value, Theme.AUTO)
                self.assertTrue(isDarkTheme())
                self.assertIn("#f0b85a", window.game_mode_hint_label.styleSheet())
                self.assertIn("rgba(45, 45, 45", window._preset_banner.styleSheet())

                # 系统从深色切到浅色：即使 themeMode 已经是 AUTO，也必须重刷主题与自定义控件
                with mock.patch("darkdetect.theme", return_value="Light"):
                    window._on_system_theme_event()
                self.assertFalse(isDarkTheme())
                self.assertIn("#b06c00", window.game_mode_hint_label.styleSheet())
                self.assertIn("rgba(252, 252, 252", window._preset_banner.styleSheet())
                self.assertIn("color: black", window.titleBar.styleSheet())

                # 再切回深色
                with mock.patch("darkdetect.theme", return_value="Dark"):
                    window._on_system_theme_event()
                self.assertTrue(isDarkTheme())
                self.assertIn("#f0b85a", window.game_mode_hint_label.styleSheet())
                self.assertIn("rgba(45, 45, 45", window._preset_banner.styleSheet())
                self.assertIn("color: white", window.titleBar.styleSheet())
            finally:
                restore = "auto" if previous_mode == Theme.AUTO else ("light" if previous_mode == Theme.LIGHT else "dark")
                widgets.apply_theme_mode(restore)
                self._close(window)

    def test_fixed_theme_ignores_system_flip_and_reasserts_mica(self):
        from qfluentwidgets import Theme, isDarkTheme, qconfig
        from mimonitor_toolbox import widgets

        p1, p2 = self._settings_patches({"theme": "dark"})
        with p1, p2:
            window = self._app()
            previous_mode = qconfig.themeMode.value
            try:
                widgets.apply_theme_mode("dark")
                self.assertEqual(qconfig.themeMode.value, Theme.DARK)
                self.assertTrue(isDarkTheme())

                with mock.patch("darkdetect.theme", return_value="Light"), \
                        mock.patch.object(window, "isMicaEffectEnabled", return_value=True), \
                        mock.patch.object(window, "_onThemeChangedFinished") as mica_mock:
                    window._on_system_theme_event()

                self.assertTrue(isDarkTheme())
                mica_mock.assert_called_once()
            finally:
                restore = "auto" if previous_mode == Theme.AUTO else ("light" if previous_mode == Theme.LIGHT else "dark")
                widgets.apply_theme_mode(restore)
                self._close(window)


class HdrPictureModeFollowUiTests(TrayTestBase):
    """Issue #45（Route A）：画面设置页「HDR 切换时保持当前画面模式」开关位置、持久化与预设激活时置灰提示。"""

    def test_hdr_follow_switch_lives_in_picture_mode_card_and_persists(self):
        from mimonitor_toolbox import display_features as df_module
        from mimonitor_toolbox import pages as pages_module

        settings = {"hdr_picture_mode_follow_enabled": False, "active_preset_id": None}
        with mock.patch.object(pages_module, "load_settings", side_effect=lambda: dict(settings)), \
                mock.patch.object(df_module, "load_settings", side_effect=lambda: dict(settings)), \
                mock.patch.object(df_module, "update_settings", side_effect=settings.update):
            window = self._app()
            try:
                sw = getattr(window, "chk_hdr_picture_mode_follow", None)
                title_lbl = getattr(window, "hdr_picture_mode_follow_title_label", None)
                self.assertIsNotNone(sw)
                self.assertIsNotNone(title_lbl)
                self.assertIs(sw.parent(), window.mode_btns[14].parent())
                self.assertFalse(sw.isChecked())
                self.assertTrue(sw.isEnabled())
                self.assertEqual(title_lbl.text(), "HDR 切换时保持当前画面模式")

                sw.setChecked(True)
                self.assertTrue(settings["hdr_picture_mode_follow_enabled"])
                sw.setChecked(False)
                self.assertFalse(settings["hdr_picture_mode_follow_enabled"])
            finally:
                self._close(window)

        # 启动时读取已保存的 True 状态
        settings_on = {"hdr_picture_mode_follow_enabled": True, "active_preset_id": None}
        with mock.patch.object(pages_module, "load_settings", side_effect=lambda: dict(settings_on)), \
                mock.patch.object(df_module, "load_settings", side_effect=lambda: dict(settings_on)):
            window_on = self._app()
            try:
                self.assertTrue(window_on.chk_hdr_picture_mode_follow.isChecked())
                self.assertTrue(window_on.chk_hdr_picture_mode_follow.isEnabled())
                self.assertEqual(
                    window_on.hdr_picture_mode_follow_title_label.text(),
                    "HDR 切换时保持当前画面模式",
                )
            finally:
                self._close(window_on)

    def test_hdr_follow_switch_disabled_and_labeled_when_preset_active(self):
        from mimonitor_toolbox import display_features as df_module
        from mimonitor_toolbox import pages as pages_module

        settings = {
            "hdr_picture_mode_follow_enabled": True,
            "active_preset_id": "p1",
            "presets": [{"id": "p1", "name": "办公", "values": {"picture_mode": 14}}],
        }
        with mock.patch.object(pages_module, "load_settings", side_effect=lambda: dict(settings)), \
                mock.patch.object(df_module, "load_settings", side_effect=lambda: dict(settings)):
            window = self._app()
            try:
                sw = window.chk_hdr_picture_mode_follow
                title_lbl = window.hdr_picture_mode_follow_title_label

                # 启动时已激活预设：开关置灰、标题带括号说明、SwitchButton 开/关文案不被破坏
                self.assertFalse(sw.isEnabled())
                self.assertEqual(
                    title_lbl.text(),
                    "HDR 切换时保持当前画面模式（当前已使用预设，不允许启用记忆）",
                )
                self.assertEqual(sw.toolTip(), pages_module.MEMORY_TAKEOVER_HINT)
                self.assertEqual(sw.getOnText(), "开")
                self.assertEqual(sw.getOffText(), "关")

                # 退出预设后恢复启用与原始标题
                settings["active_preset_id"] = None
                window._preset_sync()
                self.assertTrue(sw.isEnabled())
                self.assertEqual(title_lbl.text(), "HDR 切换时保持当前画面模式")

                # 再次激活预设后重新置灰并恢复后缀提示
                settings["active_preset_id"] = "p1"
                window._preset_sync()
                self.assertFalse(sw.isEnabled())
                self.assertEqual(
                    title_lbl.text(),
                    "HDR 切换时保持当前画面模式（当前已使用预设，不允许启用记忆）",
                )
            finally:
                self._close(window)


class DualSlotPresetUiTests(TrayTestBase):
    """双槽预设（SDR + HDR）卡片摘要徽标与顶部指示条实时联动 UI 测试。"""

    def _card_captions(self, window):
        from mimonitor_toolbox.widgets import PresetCard

        cards = {}
        layout = window.preset_flow_host.flow()
        for idx in range(layout.count()):
            widget = layout.itemAt(idx).widget()
            if isinstance(widget, PresetCard):
                labels = [lbl.text() for lbl in widget.findChildren(QLabel)]
                cards[widget.preset_id] = labels
        return cards

    def test_preset_cards_count_unique_keys_across_slots_without_slot_badges(self):
        from mimonitor_toolbox import display_features as df_module
        from mimonitor_toolbox import pages as pages_module

        settings = {
            "active_preset_id": None,
            "preset_snapshot": {
                "source": "纯HDR快照",
                "values": {},
                "hdr_values": {"picture_mode": 18, "picture_backlight": 95},
                "at": "2026-12-22 19:00:00",
            },
            "presets": [
                {
                    "id": "p_dual",
                    "name": "双槽预设",
                    "values": {
                        "picture_mode": 14,
                        "picture_backlight": 50,
                        "volume_music_speaker": 40,
                    },
                    "hdr_values": {
                        "picture_mode": 18,
                        "picture_backlight": 95,
                        "picture_local_dimming": 3,
                    },
                },
                {
                    "id": "p_hdr_only",
                    "name": "仅HDR预设",
                    "values": {"volume_music_speaker": 30},
                    "hdr_values": {
                        "picture_mode": 16,
                        "picture_backlight": 100,
                    },
                },
                {
                    "id": "p_sdr_only",
                    "name": "普通SDR预设",
                    "values": {
                        "picture_mode": 14,
                        "picture_backlight": 45,
                    },
                },
                {
                    "id": "p_no_pic",
                    "name": "关闭画质",
                    "options": {
                        "picture": False,
                        "display_sync": False,
                        "game_tools": False,
                        "screen_light": False,
                        "audio": True,
                    },
                    "values": {
                        "picture_mode": 14,
                        "volume_music_speaker": 50,
                    },
                    "hdr_values": {
                        "picture_mode": 18,
                        "picture_backlight": 95,
                    },
                },
            ],
        }
        with mock.patch.object(pages_module, "load_settings", side_effect=lambda: dict(settings)), \
                mock.patch.object(df_module, "load_settings", side_effect=lambda: dict(settings)):
            window = self._app()
            try:
                window._preset_sync()
                captions = self._card_captions(window)

                # 双槽去重计数：picture_mode, picture_backlight, picture_local_dimming, volume_music_speaker = 4 项
                # 卡片不再显示 "已存 SDR/HDR" / "仅 HDR 画质" 徽标
                dual_text = " ".join(captions["p_dual"])
                self.assertIn("4 项设置", dual_text)
                self.assertNotIn("已存 SDR/HDR", dual_text)
                self.assertNotIn("仅 HDR 画质", dual_text)

                # 仅 HDR 画质：volume + picture_mode + picture_backlight = 3 项（不显示 0 项设置、不显示徽标）
                hdr_text = " ".join(captions["p_hdr_only"])
                self.assertIn("3 项设置", hdr_text)
                self.assertNotIn("已存 SDR/HDR", hdr_text)
                self.assertNotIn("仅 HDR 画质", hdr_text)

                # 普通/旧 SDR 预设：保持简洁格式
                sdr_text = " ".join(captions["p_sdr_only"])
                self.assertIn("2 项设置", sdr_text)
                self.assertNotIn("已存 SDR/HDR", sdr_text)
                self.assertNotIn("仅 HDR 画质", sdr_text)

                # 关闭画质大项时：不统计 hdr_values 且不显示徽标
                no_pic_text = " ".join(captions["p_no_pic"])
                self.assertIn("1 项设置", no_pic_text)
                self.assertNotIn("已存 SDR/HDR", no_pic_text)
                self.assertNotIn("仅 HDR 画质", no_pic_text)

                # 「无预设」基线卡能识别仅含 hdr_values 的快照
                layout = window.preset_flow_host.flow()
                baseline_card = next(
                    layout.itemAt(i).widget()
                    for i in range(layout.count())
                    if isinstance(layout.itemAt(i).widget(), PresetCard)
                    and layout.itemAt(i).widget().preset_id == BASELINE_PRESET_ID
                )
                self.assertIn("纯HDR快照", baseline_card.toolTip())
            finally:
                self._close(window)

    def test_preset_banner_updates_live_across_hdr_transitions(self):
        from mimonitor_toolbox import display_features as df_module
        from mimonitor_toolbox import pages as pages_module

        settings = {
            "active_preset_id": "p1",
            "presets": [{
                "id": "p1",
                "name": "观影",
                "values": {"picture_mode": 9, "volume_music_speaker": 45},
                "hdr_values": {"picture_mode": 17, "picture_backlight": 95},
            }],
        }
        with mock.patch.object(pages_module, "load_settings", side_effect=lambda: dict(settings)), \
                mock.patch.object(df_module, "load_settings", side_effect=lambda: dict(settings)):
            window = self._app()
            try:
                # 1) 基线 SDR -> 顶部指示条显示 SDR 槽位提示
                window._on_hdr_memory_state_detected(False, "Windows HDR")
                self.assertEqual(
                    window._preset_banner.text_label.text(),
                    "当前使用的预设「观影」· SDR，画质改动将保存到 SDR 配置",
                )

                # 2) SDR -> HDR -> 顶部指示条实时切换为 HDR 槽位提示
                window._on_hdr_memory_state_detected(True, "Windows HDR")
                self.assertEqual(
                    window._preset_banner.text_label.text(),
                    "当前使用的预设「观影」· HDR，画质改动将保存到 HDR 配置",
                )

                # 3) HDR 状态未知 -> 回退通用文案
                window._hdr_windows_state = None
                window._reconcile_hdr_memory_state("信号未知")
                self.assertEqual(
                    window._preset_banner.text_label.text(),
                    "当前使用的预设「观影」，修改的内容将保存到预设",
                )

                # 4) picture=False 时即使在 HDR 也展示通用文案
                window._hdr_windows_state = True
                settings["presets"][0]["options"] = {"picture": False, "audio": True}
                window._update_preset_banner()
                self.assertEqual(
                    window._preset_banner.text_label.text(),
                    "当前使用的预设「观影」，修改的内容将保存到预设",
                )
            finally:
                self._close(window)

    def test_preset_toggle_tray_updates_switches_in_place_without_recreating_cards(self):
        from PyQt6.QtCore import QAbstractAnimation
        from mimonitor_toolbox import display_features as df_module
        from mimonitor_toolbox import pages as pages_module
        from mimonitor_toolbox.presets import TRAY_PRESET_LIMIT
        from mimonitor_toolbox.widgets import PresetCard

        settings = {
            "active_preset_id": None,
            "tray_presets": ["p1"],
            "presets": [
                {"id": "p1", "name": "预设1", "values": {"picture_mode": 14}},
                {"id": "p2", "name": "预设2", "values": {"picture_mode": 10}},
                {"id": "p3", "name": "预设3", "values": {"picture_mode": 9}},
                {"id": "p4", "name": "预设4", "values": {"picture_mode": 14}},
                {"id": "p5", "name": "预设5", "values": {"picture_mode": 14}},
            ],
        }
        with mock.patch.object(pages_module, "load_settings", side_effect=lambda: dict(settings)), \
                mock.patch.object(pages_module, "update_settings", side_effect=settings.update), \
                mock.patch.object(df_module, "load_settings", side_effect=lambda: dict(settings)):
            window = self._app()
            try:
                window._preset_sync()
                initial_cards = {card.preset_id: card for card in window._preset_cards}
                all_pids = (BASELINE_PRESET_ID, "p1", "p2", "p3", "p4", "p5")
                self.assertEqual(set(initial_cards), set(all_pids))

                # 重建后已选中的 p1 卡片不应播放滑动动画，且滑块位于开启终点
                p1_indicator = initial_cards["p1"].tray_switch.indicator
                self.assertNotEqual(
                    p1_indicator.slideAni.state(),
                    QAbstractAnimation.State.Running,
                )
                self.assertEqual(p1_indicator.sliderX, 25)
                self.assertEqual(initial_cards["p2"].tray_switch.indicator.sliderX, 5)

                # 监听每张卡片 tray_switch.setChecked 调用，确认拨动一张卡片时其它卡片开关不被重设
                set_checked_calls = {pid: [] for pid in initial_cards}
                for pid, card in initial_cards.items():
                    orig_set = card.tray_switch.setChecked

                    def _wrap(checked, _pid=pid, _orig=orig_set):
                        set_checked_calls[_pid].append(bool(checked))
                        return _orig(checked)

                    card.tray_switch.setChecked = _wrap

                # 拨动 p2 开（模拟用户点开关后触发 _preset_toggle_tray）
                initial_cards["p2"].tray_switch.setChecked(True)
                set_checked_calls["p2"].clear()
                window._preset_toggle_tray("p2", True)

                after_cards = {card.preset_id: card for card in window._preset_cards}
                for pid, card in initial_cards.items():
                    self.assertIs(after_cards[pid], card)
                self.assertEqual(settings["tray_presets"], ["p1", "p2"])
                for pid in all_pids:
                    self.assertEqual(set_checked_calls[pid], [])

                # 拨动 p3、p4 开 -> 达到上限 4：未选中的 baseline 与 p5 应就地置灰，且不重设任何开关状态
                for pid in ("p3", "p4"):
                    initial_cards[pid].tray_switch.setChecked(True)
                    set_checked_calls[pid].clear()
                    window._preset_toggle_tray(pid, True)

                self.assertEqual(len(settings["tray_presets"]), TRAY_PRESET_LIMIT)
                for pid, card in initial_cards.items():
                    self.assertIs(window._preset_cards[list(initial_cards).index(pid)], card)
                self.assertFalse(initial_cards["p5"].tray_switch.isEnabled())
                self.assertIn(str(TRAY_PRESET_LIMIT), initial_cards["p5"].tray_switch.toolTip())
                for pid in all_pids:
                    self.assertEqual(set_checked_calls[pid], [])

                # 超上限强行拨动 p5 开：仅把 p5 拨回 False，其他卡片与卡片实例全部不动
                initial_cards["p5"].tray_switch.blockSignals(True)
                initial_cards["p5"].tray_switch.setChecked(True)
                initial_cards["p5"].tray_switch.blockSignals(False)
                set_checked_calls["p5"].clear()
                window._preset_toggle_tray("p5", True)
                self.assertEqual(settings["tray_presets"], ["p1", "p2", "p3", "p4"])
                self.assertFalse(initial_cards["p5"].tray_switch.isChecked())
                self.assertEqual(set_checked_calls["p5"], [False])
                for pid in (BASELINE_PRESET_ID, "p1", "p2", "p3", "p4"):
                    self.assertEqual(set_checked_calls[pid], [])
            finally:
                self._close(window)

    def test_preset_card_item_count_reflects_non_destructive_options_toggle(self):
        from mimonitor_toolbox import display_features as df_module
        from mimonitor_toolbox import pages as pages_module

        settings = {
            "active_preset_id": None,
            "presets": [{
                "id": "p1",
                "name": "影音",
                "values": {
                    "picture_mode": 9,
                    "picture_backlight": 50,
                    "mitv.settings.db.sound.device.output_device": 8,
                },
                "hdr_values": {
                    "picture_mode": 17,
                    "picture_local_dimming": 3,
                },
            }],
        }
        with mock.patch.object(pages_module, "load_settings", side_effect=lambda: dict(settings)), \
                mock.patch.object(df_module, "load_settings", side_effect=lambda: dict(settings)):
            window = self._app()
            try:
                # 1) 全选时：picture_mode, picture_backlight, picture_local_dimming, sound = 4 项 + 声音标签
                window._preset_sync()
                text_all = " ".join(self._card_captions(window)["p1"])
                self.assertIn("4 项设置", text_all)
                self.assertIn("声音:", text_all)

                # 2) 取消全部大项（底层 values/hdr_values 保留）：显示 0 项设置且无声音标签
                settings["presets"][0]["options"] = {
                    "picture": False,
                    "display_sync": False,
                    "game_tools": False,
                    "audio": False,
                    "screen_light": False,
                }
                window._preset_sync()
                text_none = " ".join(self._card_captions(window)["p1"])
                self.assertIn("0 项设置", text_none)
                self.assertNotIn("声音:", text_none)

                # 3) 重新勾选全部大项：立即恢复 4 项设置与声音标签
                settings["presets"][0]["options"] = {
                    "picture": True,
                    "display_sync": True,
                    "game_tools": True,
                    "audio": True,
                    "screen_light": True,
                }
                window._preset_sync()
                text_restored = " ".join(self._card_captions(window)["p1"])
                self.assertIn("4 项设置", text_restored)
                self.assertIn("声音:", text_restored)
            finally:
                self._close(window)


if __name__ == "__main__":
    unittest.main()
