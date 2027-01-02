"""显示器控制、快捷键和 HDR/模式记忆功能。"""

import contextlib
import inspect
import time

from PyQt6.QtCore import QTimer, Qt
from PyQt6.QtGui import QColor
from PyQt6.QtWidgets import QVBoxLayout, QWidget
from qfluentwidgets import BodyLabel, FluentStyleSheet, MessageBox, ToggleButton

from .core import (
    ADJUSTABLE_HOTKEY_PARAMS,
    CUSTOM_COLOR_TEMP_VALUE,
    HDR_TONE_MAPPING_UI_TO_MTK,
    LD_MEMORY_ENABLED_SETTING,
    LD_MEMORY_STATE_FILE,
    LD_MEMORY_SUSPENDED_SETTING,
    LOCAL_DIMMING_NAMES,
    MEMC_CONDITION_JNI_KEYS,
    MEMC_OPTIONS,
    MEMC_SETTINGS_KEY,
    MONITOR_MENU_KEYS,
    PICTURE_MODE_GROUPS,
    PICTURE_SCENE_NAMES,
    SCREEN_LIGHT_KEYS,
    SOUND_OUTPUT_OPTIONS,
    SOUND_OUTPUT_SETTINGS_KEY,
    SOUND_OUTPUT_VALID_VALUES,
    XIAOMI_TO_MTK_COLOR_TEMP,
    emit_detail_log,
    evaluate_memc_conditions,
    format_memc_condition_dialog,
    format_memc_label,
    format_sound_output_label,
    hdmi_edid_for,
    is_game_picture_mode,
    is_hdr_tone_mapping_picture_mode,
    is_screen_off_online,
    load_settings,
    memc_jni_key_for_mode,
    normalize_sound_output_value,
    normalize_tray_preset_ids,
    parse_hdmi_edid_flags,
    parse_hdmi_edid_int,
    parse_sound_output_value,
    primary_picture_mode,
    read_hdmi_edid_and_freesync,
    resolve_target_picture_mode,
    update_settings,
    write_memc_value,
    write_screen_light_values,
)
from .presets import (
    BASELINE_PRESET_ID,
    PICTURE_ITEMS,
    apply_preset,
    compose_preset_values,
    default_preset_options,
    filter_hdr_picture_values,
    filter_values_by_preset_options,
    find_active_task,
    find_preset,
    is_picture_setting_key,
    missing_keys,
    new_id,
    normalize_preset_options,
    resolve_preset_picture_mode,
    setting_option_group,
    split_preset_values,
    unique_name,
)
from .program320_core import project_mode_320, strip_mode_320_values
from .widgets import LoadingSpinner, OverlayResizeFilter, warning_hint_style
from .windows import (
    query_target_display_refresh_rate,
    query_windows_display_mode,
    query_windows_hdr_enabled,
    resolve_hdr_target_display,
)

_preset_overlay_filter = None

_GAME_FEATURE_DEPENDENCIES = {
    "mt_game_dynamic_ft": ("front_sight_index", 1, "准星 1"),
    "mt_game_scope_night": ("mt_game_scope", 1, "狙击镜 1.1x"),
}

_PRESET_ITEM_KEYS_BY_ID = {
    "freesync": ("freesync",),
    "mode_320": ("mode_320",),
    "picture_mode": ("picture_mode",),
    "light_sensor": ("tv_picture_light_sensor", "g_video__light_sensor_switch"),
    "backlight": ("picture_backlight", "xiaomi_picture_backlight", "g_disp__disp_back_light"),
    "black_level": ("picture_brightness",),
    "contrast": ("picture_contrast",),
    "saturation": ("picture_saturation",),
    "hue": ("picture_hue",),
    "sharpness": ("picture_sharpness",),
    "color_temp": ("picture_color_temperature",),
    "color_gains": ("picture_red_gain", "picture_green_gain", "picture_blue_gain"),
    "local_dimming": ("picture_local_dimming", "tv_picture_video_local_dimming"),
    "hdr_tone_mapping": ("settings_display_hdr_color_tone", "picture_hdr_tone_mapping"),
    "dynamic_definition": ("picture_dynamic_definition",),
    "memc": (MEMC_SETTINGS_KEY,),
    "response_time": ("picture_response_time",),
    "gamut": ("tv_picture_advanced_video_color_space", "tv_picture_video_color_space"),
    "sound_output": (SOUND_OUTPUT_SETTINGS_KEY,),
    "front_sight_index": ("front_sight_index",),
    "mt_game_dynamic_ft": ("mt_game_dynamic_ft",),
    "mt_game_scope": ("mt_game_scope",),
    "mt_game_scope_night": ("mt_game_scope_night",),
    "monitor_menu_fps_counter": ("monitor_menu_fps_counter",),
    "monitor_menu_stopwatch": ("monitor_menu_stopwatch",),
    "monitor_menu_timer": ("monitor_menu_timer",),
    "volume_music_speaker": ("volume_music_speaker",),
    "media_muted": ("media_muted",),
    "screen_light": tuple(SCREEN_LIGHT_KEYS),
}

_PRESET_LABEL_KEYS = {
    item.label: _PRESET_ITEM_KEYS_BY_ID.get(item.id, ())
    for item in PICTURE_ITEMS
}


def _is_daemon_adb(adb):
    """严格判断 adb 是否处于 Hybrid Daemon 模式（兼容 mock.Mock 与简化替身）。"""
    checker = getattr(adb, "is_daemon_mode", None)
    return callable(checker) and checker() is True


@contextlib.contextmanager
def _batch_tx(adb, prefetch_settings=(), prefetch_jni=()):
    """包装设备事务；仅在 Hybrid Daemon 模式下将多步写入合并为批量下发。"""
    with adb.transaction():
        if _is_daemon_adb(adb) and callable(getattr(adb, "batch_writes", None)):
            with adb.batch_writes(
                prefetch_settings=prefetch_settings,
                prefetch_jni=prefetch_jni,
            ):
                yield
        else:
            yield


class DisplayFeaturesMixin:
    def initialize_display_features(self):
        """初始化显示器控制缓存以及 HDR 记忆定时器。"""
        self.current_vals = {}
        self._local_dimming_toggle_suspended = False
        self._local_dimming_memory_suppress_until = 0.0
        self._ld_device_memory = {}
        self._ld_device_read_at = 0.0
        self._ld_device_reading = False
        self._ld_device_suspended_pushed = None
        self._picture_mode_switch_seq = 0
        self._cycle_hotkey_pending = {}
        self._cycle_hotkey_timers = {}
        self._control_rollback_values = {}
        self._adjust_hotkey_pending = {}
        self._adjust_hotkey_timers = {}
        self._adjust_hotkey_resolving = set()
        self._local_dimming_toggle_resolving = False
        self._media_mute_resolving = False
        self._hdr_last_state = None
        self._hdr_state_source = None
        self._hdr_windows_state = None
        self._hdr_last_known_primary_mode = None
        self._hdr_mode_follow_pending = None
        self._hdr_preset_slot_pending = None
        self._hdr_preset_slot_seq = 0
        self._hdr_memory_force_apply = False
        self._display_last_mode = None
        self._display_change_refresh_suppress_until = 0.0
        self._display_change_refresh_pending_reason = "Windows 显示变化"
        # 页面在 setup_ui 里就枚举过一次显示器并把结果缓存好了（本方法晚于它执行），
        # 这里不能把缓存清掉 —— 否则要等用户展开一次下拉才有目标屏
        self._hdr_target_display_label = getattr(self, "_hdr_target_display_label", None)
        self._hdr_target_device_name = getattr(self, "_hdr_target_device_name", None)
        self._hdr_target_displays = getattr(self, "_hdr_target_displays", None)
        self._hdr_memory_apply_timer = QTimer(self)
        self._hdr_memory_apply_timer.setSingleShot(True)
        self._hdr_memory_apply_timer.timeout.connect(self._apply_hdr_memory_for_current_state)
        self._hdr_mode_follow_timer = QTimer(self)
        self._hdr_mode_follow_timer.setSingleShot(True)
        self._hdr_mode_follow_timer.timeout.connect(self._apply_hdr_picture_mode_follow)
        self._hdr_preset_slot_timer = QTimer(self)
        self._hdr_preset_slot_timer.setSingleShot(True)
        self._hdr_preset_slot_timer.timeout.connect(self._apply_hdr_preset_slot)
        self._hdr_picture_refresh_timer = QTimer(self)
        self._hdr_picture_refresh_timer.setSingleShot(True)
        self._hdr_picture_refresh_timer.timeout.connect(
            lambda: self._refresh_picture_data_after_hdr_change()
        )
        self._display_change_refresh_timer = QTimer(self)
        self._display_change_refresh_timer.setSingleShot(True)
        self._display_change_refresh_timer.timeout.connect(
            lambda: self._refresh_pages_after_display_change()
        )
        self._preset_verify_timer = QTimer(self)
        self._preset_verify_timer.setSingleShot(True)
        self._preset_verify_timer.timeout.connect(self._verify_after_preset_apply)

    def hotkey_countdown_enabled(self):
        return bool(load_settings().get("hotkey_countdown_enabled", True))

    def hotkey_countdown_seconds(self):
        try:
            return max(0.1, float(load_settings().get("hotkey_countdown_seconds", 0.8)))
        except (TypeError, ValueError):
            return 0.8

    def effective_hotkey_delay(self):
        """快捷键实际生效前等待多久（秒）。0 表示不等待、按下即下发。"""
        if not self.hotkey_countdown_enabled():
            return 0.0
        return self.hotkey_countdown_seconds()

    @staticmethod
    def _is_checked_state(state):
        # SwitchButton 的 checkedChanged 传 bool，CheckBox 的 stateChanged 传 int。
        if isinstance(state, bool):
            return state
        try:
            state_val = int(state)
        except Exception:
            state_val = getattr(state, "value", 0)
        return state_val == Qt.CheckState.Checked.value

    def _toggle_hotkey_countdown(self, state):
        enabled = self._is_checked_state(state)
        update_settings({"hotkey_countdown_enabled": enabled})
        self._sync_countdown_enabled_ui(enabled)
        self.log(f"快捷键松手后生效（倒计时）: {'开启' if enabled else '关闭（按下立即下发）'}")

    def _cycle_action_catalog(self):
        """取值型动作目录：快捷键循环与托盘菜单共用同一份定义。

        每项为 (取值键, [(值, 名称), ...], 显示名, 执行函数)。
        """
        return {
            "picture_mode": (
                "picture_mode",
                [(14, "标准"), (10, "游戏"), (9, "电影")],
                "画面模式",
                lambda val, name: self._set_mode(val, name)
            ),
            "local_dimming": (
                "picture_local_dimming",
                [(0, "关"), (1, "低"), (2, "中"), (3, "高")],
                "精密控光",
                lambda val, name: self._jni("g_video__vid_local_dimming", val, "picture_local_dimming", f"精密控光: {name}", "tv_picture_video_local_dimming")
            ),
            "color_space": (
                "tv_picture_advanced_video_color_space",
                [(0, "自动"), (3, "sRGB"), (6, "DCI-P3"), (4, "AdobeRGB"), (5, "BT2020"), (7, "BT709")],
                "色域",
                lambda val, name: self._jni("g_video__vid_gamut_mapping_mode", val, "tv_picture_advanced_video_color_space", f"色域: {name}", "tv_picture_video_color_space")
            ),
            "color_temp": (
                "picture_color_temperature",
                [(0, "冷色"), (1, "标准"), (2, "暖色"), (8, "原色"), (3, "自定义")],
                "色温",
                lambda val, name: self._set_color_temp(XIAOMI_TO_MTK_COLOR_TEMP.get(val, 2), val, f"色温: {name}")
            ),
            "response_time": (
                "picture_response_time",
                [(1, "普通"), (2, "快速"), (3, "高速")],
                "灰阶响应时间",
                lambda val, name: self._jni("g_video__vid_od_response_time", val, "picture_response_time", f"响应时间: {name}")
            ),
            "memc": (
                MEMC_SETTINGS_KEY,
                list(MEMC_OPTIONS),
                "运动补偿",
                lambda val, name: self._set_memc(val, name),
            ),
            "crosshair": (
                "front_sight_index",
                [(0, "关"), (1, "1"), (2, "2"), (3, "3"), (4, "4"), (5, "5")],
                "准星",
                lambda val, name: self._fs(val),
            ),
            "dynamic_crosshair": (
                "mt_game_dynamic_ft",
                [(0, "关"), (1, "开")],
                "动态准星",
                lambda val, name: self._set_game_feature("mt_game_dynamic_ft", val, f"动态准星: {name}"),
            ),
            "sniper_scope": (
                "mt_game_scope",
                [(0, "关"), (1, "1.1x"), (3, "1.3x"), (5, "1.5x"), (7, "1.7x"), (10, "2.0x")],
                "狙击镜",
                lambda val, name: self._set_game_feature("mt_game_scope", val, f"狙击镜: {name}"),
            ),
            "sniper_scope_night": (
                "mt_game_scope_night",
                [(0, "关"), (1, "开")],
                "狙击镜夜视",
                lambda val, name: self._set_game_feature("mt_game_scope_night", val, f"狙击镜夜视: {name}"),
            ),
            "mode_320": (
                "mode_320",
                [(0, "关"), (1, "开")],
                "320Hz 竞技模式",
                lambda val, name: self._320(val == 1),
            ),
            "freesync": (
                "freesync",
                [(0, "关"), (1, "开")],
                "FreeSync Pro",
                lambda val, name: self._fsync(val == 1)
            ),
            "fps_counter": (
                "monitor_menu_fps_counter",
                [(0, "关"), (1, "刷新率"), (2, "柱状图")],
                "FPS 计数器",
                lambda val, name: self._set("monitor_menu_fps_counter", val, f"FPS: {name}"),
            ),
            "stopwatch": (
                "monitor_menu_stopwatch",
                [(0, "关"), (1, "开")],
                "秒表",
                lambda val, name: self._set("monitor_menu_stopwatch", val, f"秒表: {name}"),
            ),
            "game_timer": (
                "monitor_menu_timer",
                [(0, "关"), (60, "1分钟"), (300, "5分钟"), (1800, "30分钟"), (3600, "60分钟")],
                "定时器",
                lambda val, name: self._set("monitor_menu_timer", val, f"定时器: {name}"),
            ),
            "input_source": (
                "mitv.tvplayer.hdmi.last.source",
                [(23, "HDMI 1"), (24, "HDMI 2"), (29, "DP"), (30, "USBC")],
                "信号源切换",
                lambda val, name: self._set("mitv.tvplayer.hdmi.last.source", val, f"信号源: {name}")
            ),
            "sound_output": (
                SOUND_OUTPUT_SETTINGS_KEY,
                list(SOUND_OUTPUT_OPTIONS),
                "声音输出",
                lambda val, name: self.set_sound_output(val, name),
            ),
        }

    def tray_entry_catalog(self):
        """托盘右键菜单可选的条目目录。

        两类：取值型（复用快捷键的循环动作定义）与数值型（复用可调快捷键参数，
        菜单里只给「增大 / 减小」，不把 1~100 全铺开）。
        """
        entries = []
        for entry_id, (_sk, options, label, _exec) in self._cycle_action_catalog().items():
            entries.append({
                "id": entry_id,
                "label": label,
                "kind": "options",
                "options": list(options),
            })
        for param, cfg in ADJUSTABLE_HOTKEY_PARAMS.items():
            entries.append({
                "id": param,
                "label": cfg.get("label", param),
                "kind": "stepper",
                "min": cfg.get("min", 0),
                "max": cfg.get("max", 100),
                "step": cfg.get("step", 1),
            })
        return entries

    def tray_entry(self, entry_id):
        for entry in self.tray_entry_catalog():
            if entry["id"] == entry_id:
                return entry
        return None

    def tray_entry_value(self, entry_id):
        """该条目当前值（供菜单打勾）。未知时返回 None。"""
        entry = self.tray_entry(entry_id)
        if not entry:
            return None
        if entry["kind"] == "options":
            key = self._cycle_action_catalog()[entry_id][0]
            cfg = None
        else:
            cfg = ADJUSTABLE_HOTKEY_PARAMS[entry_id]
            key = cfg.get("setting")
        raw = getattr(self, "current_vals", {}).get(key)
        if raw in (None, "", "null", "N/A"):
            return None
        if entry_id == "sound_output":
            return normalize_sound_output_value(raw)
        try:
            val = int(raw)
        except (TypeError, ValueError):
            return None
        if entry_id == "picture_mode":
            primary = primary_picture_mode(val)
            return primary if primary is not None else val
        if cfg is not None:
            if cfg.get("ui_offset"):
                val += int(cfg["ui_offset"])
            val = max(cfg.get("min", 0), min(cfg.get("max", 100), val))
        return val

    def tray_apply_option(self, entry_id, value):
        """托盘菜单里选中某个取值。"""
        if not getattr(self, "adb_connected", False):
            return
        catalog = self._cycle_action_catalog()
        if entry_id not in catalog:
            return
        _sk, options, _label, exec_fn = catalog[entry_id]
        name = next((n for v, n in options if v == value), str(value))
        current = self.tray_entry_value(entry_id)
        if current is not None and int(current) == int(value):
            if entry_id == "input_source":
                self._switch_source_if_not_displayed(int(value), f"信号源: {name}")
            return
        exec_fn(value, name)

    def tray_set_value(self, entry_id, value):
        """托盘菜单里拖动滑块设定数值型条目的值（去抖提交）。"""
        if not getattr(self, "adb_connected", False):
            return
        cfg = ADJUSTABLE_HOTKEY_PARAMS.get(entry_id)
        if not cfg:
            return
        target = max(cfg.get("min", 0), min(cfg.get("max", 100), int(value)))
        self._stage_adjustable_display_value(entry_id, cfg, target, show_hud=False, min_delay=0.3)

    def trigger_hotkey_action(self, action):
        controller = getattr(self, "_program320_controller", None)
        if action == "program320_pause_toggle":
            if controller is not None:
                controller.toggle_pause()
            return
        if not getattr(self, "adb_connected", False):
            return

        if action == "local_dimming_toggle_off":
            self._toggle_local_dimming_off_hotkey()
            return
        if action == "volume_mute_toggle":
            self.toggle_media_mute(show_hud=True)
            return

        catalog = self._cycle_action_catalog()
        direct_sources = {
            "input_source_hdmi1": (23, "HDMI 1"),
            "input_source_hdmi2": (24, "HDMI 2"),
            "input_source_dp": (29, "DP"),
            "input_source_usbc": (30, "USBC"),
        }
        if action in direct_sources:
            target_val, target_name = direct_sources[action]
            self._stage_direct_source_hotkey(target_val, target_name)
            return

        actions_map = {
            "picture_mode_cycle": catalog["picture_mode"],
            "local_dimming_cycle": catalog["local_dimming"],
            "color_space_cycle": catalog["color_space"],
            "color_temp_cycle": catalog["color_temp"],
            "response_time_cycle": catalog["response_time"],
            "memc_cycle": catalog["memc"],
            "mode_320_toggle": catalog["mode_320"],
            "freesync_toggle": catalog["freesync"],
            "sound_output_cycle": catalog["sound_output"],
        }

        if action not in actions_map:
            return

        self._stage_cycle_hotkey_action(action, *actions_map[action])

    @staticmethod
    def _normalize_cycle_value(sk, raw):
        if raw in (None, "", "null", "N/A"):
            return None
        if sk == SOUND_OUTPUT_SETTINGS_KEY:
            norm = normalize_sound_output_value(raw)
            return norm if norm is not None else raw
        try:
            return int(str(raw).strip())
        except (TypeError, ValueError):
            return raw

    def _stage_cycle_hotkey_action(self, action, sk, state_tuples, label_name, exec_fn):
        pending = self._cycle_hotkey_pending.get(action)
        current_vals = getattr(self, "current_vals", {})
        if pending:
            curr_val = pending.get("value")
            original_value = pending.get("original")
        else:
            has_orig = sk in current_vals
            original_value = current_vals.get(sk) if has_orig else None
            curr_val = original_value if has_orig else state_tuples[0][0]

        norm_curr = self._normalize_cycle_value(sk, curr_val)
        curr_idx = -1
        for idx, (val, _name) in enumerate(state_tuples):
            if val == norm_curr or (
                sk == "picture_mode" and norm_curr in PICTURE_MODE_GROUPS.get(val, ())
            ):
                curr_idx = idx
                break

        next_idx = (curr_idx + 1) % len(state_tuples)
        next_val, next_name = state_tuples[next_idx]

        self._schedule_staged_cycle_hotkey(
            action, sk, label_name, next_val, next_name, original_value, exec_fn
        )

    def _stage_direct_source_hotkey(self, target_val, target_name):
        sk = "mitv.tvplayer.hdmi.last.source"
        action_key = "input_source_direct"
        pending = self._cycle_hotkey_pending.get(action_key)
        current_vals = getattr(self, "current_vals", {})
        if pending:
            original_value = pending.get("original")
        else:
            original_value = current_vals.get(sk) if sk in current_vals else None
        self._schedule_staged_cycle_hotkey(
            action_key,
            sk,
            "信号源",
            target_val,
            target_name,
            original_value,
            lambda val, name: self._set(sk, val, f"信号源: {name}"),
        )

    def _schedule_staged_cycle_hotkey(
        self, action, sk, label_name, next_val, next_name, original_value, exec_fn
    ):
        manual_token = None
        if sk == "mode_320":
            try:
                manual_token = self._begin_manual_320(next_val == 1)
            except Exception as exc:
                self._cancel_cycle_hotkey_action(action)
                self.log(f"320Hz 手动交接失败，操作已取消：{exc}")
                return
            old_pending = self._cycle_hotkey_pending.get(action)
            if old_pending is not None:
                self._end_manual_320(old_pending.get("manual_token"))
        self._cycle_hotkey_pending[action] = {
            "sk": sk,
            "label": label_name,
            "name": next_name,
            "value": next_val,
            "original": original_value,
            "exec": exec_fn,
            "manual_token": manual_token,
        }
        self._preview_cycle_hotkey_value(sk, next_val)

        delay = self.effective_hotkey_delay()
        if getattr(self, "osd", None):
            # 等待期间显示倒计时进度条；关闭倒计时则不带进度条
            self.osd.show_hud(label_name, next_name, countdown=delay or None)

        timer = self._cycle_hotkey_timers.get(action)
        if timer is None:
            timer = QTimer(self)
            timer.setSingleShot(True)
            timer.timeout.connect(lambda a=action: self._commit_cycle_hotkey_action(a))
            self._cycle_hotkey_timers[action] = timer
        timer.stop()
        if delay <= 0:
            # 关掉倒计时：立即下发，不等
            self._commit_cycle_hotkey_action(action)
            return
        timer.setInterval(int(delay * 1000))
        timer.start()

    def _cancel_cycle_hotkey_action(self, action):
        """取消尚未提交的倒计时，并结束已登记的人工交接。"""
        timer = self._cycle_hotkey_timers.get(action)
        if timer is not None:
            timer.stop()
        pending = self._cycle_hotkey_pending.pop(action, None)
        if pending is None:
            return
        try:
            sk = pending["sk"]
            if sk == "mode_320" and not self._manual_320_token_is_current(pending.get("manual_token")):
                return
            self._restore_control_state(
                sk, pending.get("original"),
                emit_signal=(sk != "picture_mode"), jni=(sk == "freesync"),
            )
        finally:
            self._end_manual_320(pending.get("manual_token"))

    def _preview_cycle_hotkey_value(self, sk, value):
        self.current_vals[sk] = value
        if sk == "picture_mode":
            self._highlight_mode(value)
            return
        if sk == "freesync":
            self.jni_values_signal.emit({sk: value})
            return
        self.values_signal.emit({sk: value})

    def _restore_control_state(self, key, previous, *, emit_signal=False, jni=False, extra_keys=()):
        """在操作失败或未连接中止时回滚单个控制项缓存与 UI 状态。"""
        current_vals = getattr(self, "current_vals", None)
        if previous is None:
            if isinstance(current_vals, dict):
                current_vals.pop(key, None)
                for ek in extra_keys:
                    current_vals.pop(ek, None)
            if key == "picture_mode":
                highlight_mode = getattr(self, "_highlight_mode", None)
                if callable(highlight_mode):
                    highlight_mode(None)
            else:
                highlight = getattr(self, "_optimistic_highlight", None)
                if callable(highlight):
                    highlight(key, None)
            if key == SOUND_OUTPUT_SETTINGS_KEY:
                sound_label = getattr(self, "sound_output_label", None)
                if sound_label is not None:
                    sound_label.setText("--")
            elif key == "media_muted":
                mute_btn = getattr(self, "sound_mute_btn", None)
                highlight_btn = getattr(self, "_highlight_btn", None)
                if mute_btn is not None and callable(highlight_btn):
                    highlight_btn(mute_btn, False)
            return

        if isinstance(current_vals, dict):
            current_vals[key] = previous
            for ek in extra_keys:
                current_vals[ek] = previous
        if emit_signal:
            payload = {key: previous, **{ek: previous for ek in extra_keys}}
            sig = getattr(self, "jni_values_signal" if jni else "values_signal", None)
            if sig is not None:
                sig.emit(payload)
        if key == "picture_mode":
            highlight_mode = getattr(self, "_highlight_mode", None)
            if callable(highlight_mode):
                highlight_mode(previous)
        else:
            highlight = getattr(self, "_optimistic_highlight", None)
            if callable(highlight):
                highlight(key, previous)
        if key == "tv_picture_light_sensor":
            sync_switch = getattr(self, "_sync_light_sensor_switch", None)
            if callable(sync_switch):
                sync_switch(str(previous).strip() == "1")
        elif key == SOUND_OUTPUT_SETTINGS_KEY:
            sound_label = getattr(self, "sound_output_label", None)
            if sound_label is not None:
                sound_label.setText(format_sound_output_label(previous))

    def _commit_cycle_hotkey_action(self, action):
        pending = self._cycle_hotkey_pending.pop(action, None)
        if pending and pending["sk"] == "mode_320" and not self._manual_320_token_is_current(pending.get("manual_token")):
            self._end_manual_320(pending.get("manual_token"))
            return
        if getattr(self, "osd", None):
            self.osd.end_countdown()
        if not pending:
            return
        sk = pending["sk"]
        original = pending.get("original")
        if not getattr(self, "adb_connected", False):
            try:
                self._restore_control_state(
                    sk, original, emit_signal=(sk != "picture_mode"), jni=(sk == "freesync")
                )
            finally:
                self._end_manual_320(pending.get("manual_token"))
            return
        next_val = pending["value"]
        next_name = pending["name"]
        self._control_rollback_values[sk] = original
        try:
            if sk == "mode_320":
                self._320(next_val == 1, origin="hotkey", manual_token=pending.get("manual_token"))
            else:
                pending["exec"](next_val, next_name)
        except Exception as e:
            self._control_rollback_values.pop(sk, None)
            self._restore_control_state(
                sk, original, emit_signal=(sk != "picture_mode"), jni=(sk == "freesync")
            )
            self.log(f"快捷键执行失败: {e}")

    def _take_control_previous(self, key):
        if key in self._control_rollback_values:
            return self._control_rollback_values.pop(key)
        return self.current_vals.get(key)

    def _get_current_local_dimming_value(self):
        val = getattr(self, "current_vals", {}).get("picture_local_dimming")
        try:
            return max(0, min(3, int(val)))
        except Exception:
            return 0

    def _get_saved_local_dimming_toggle_value(self):
        try:
            val = int(load_settings().get("local_dimming_toggle_last_value", 3))
        except Exception:
            val = 3
        return max(1, min(3, val))

    def _save_local_dimming_toggle_value(self, value):
        try:
            value = max(1, min(3, int(value)))
        except Exception:
            value = 3
        update_settings({"local_dimming_toggle_last_value": value})

    def _toggle_local_dimming_off_hotkey(self):
        if "picture_local_dimming" not in self.current_vals:
            if self._local_dimming_toggle_resolving:
                return
            self._local_dimming_toggle_resolving = True
            result = {}

            def operation():
                result["value"] = self.query_setting_or_jni("picture_local_dimming", check=True)

            def success():
                self._local_dimming_toggle_resolving = False
                self.current_vals["picture_local_dimming"] = result["value"]
                self._toggle_local_dimming_off_hotkey()

            def failure():
                self._local_dimming_toggle_resolving = False

            self._run_adb_action("读取精密控光", operation, success, failure)
            return

        current = self._get_current_local_dimming_value()
        if current > 0:
            self._save_local_dimming_toggle_value(current)
            target = 0
            self._local_dimming_toggle_suspended = True
            message = f"精密控光开关: 已记录 {LOCAL_DIMMING_NAMES.get(current, current)}，切换为关"
        else:
            target = self._get_saved_local_dimming_toggle_value()
            self._local_dimming_toggle_suspended = False
            message = f"精密控光开关: 恢复 {LOCAL_DIMMING_NAMES.get(target, target)}"

        self._local_dimming_memory_suppress_until = time.monotonic() + 3.0
        value_name = LOCAL_DIMMING_NAMES.get(target, str(target))
        if getattr(self, "osd", None):
            self.osd.show_hud("精密控光", value_name)
        self._set_local_dimming_toggle_value(target, message)

    def _apply_local_dimming(
        self,
        value,
        action_label,
        message,
        *,
        require_connection=True,
        optimistic_signal=False,
        note_change=True,
        on_failure=None,
    ):
        """写入精密控光的统一实现（快捷键开关与 HDR/SDR 记忆共用）。"""
        if require_connection and not self.check_connection():
            return
        value = max(0, min(3, int(value)))
        self._mark_adb_busy(2.5)
        previous = self._take_control_previous("picture_local_dimming")
        if optimistic_signal:
            self.current_vals["picture_local_dimming"] = value
            self.current_vals["tv_picture_video_local_dimming"] = value
            self.values_signal.emit({
                "picture_local_dimming": value,
                "tv_picture_video_local_dimming": value,
            })

        def operation():
            with _batch_tx(self.adb):
                self.adb.jni_set("g_video__vid_local_dimming", value, check=True)
                self.adb.put("picture_local_dimming", str(value), check=True)
                self.adb.put("tv_picture_video_local_dimming", str(value), check=True)
                self.adb.refresh_pq(check=True)

        def success():
            if note_change:
                self._note_picture_change()
            self.log(message)
            if not optimistic_signal:
                self.current_vals["picture_local_dimming"] = value
                self.current_vals["tv_picture_video_local_dimming"] = value
                self._optimistic_highlight("picture_local_dimming", value)

        def failure():
            if callable(on_failure):
                on_failure()
            self._restore_control_state(
                "picture_local_dimming",
                previous,
                emit_signal=optimistic_signal,
                extra_keys=("tv_picture_video_local_dimming",),
            )

        self._run_adb_action(action_label, operation, success, failure)

    def _set_local_dimming_toggle_value(self, value, message):
        def reset_toggle():
            self._local_dimming_toggle_suspended = False

        self._apply_local_dimming(
            value,
            "精密控光",
            message,
            require_connection=True,
            optimistic_signal=False,
            note_change=True,
            on_failure=reset_toggle,
        )

    def _sync_light_sensor_switch(self, on):
        """同步「自动调整亮度」开关控件状态，不触发写入。"""
        switch = getattr(self, "light_sensor_switch", None)
        if switch is None:
            return
        was_blocked = switch.blockSignals(True)
        try:
            switch.setChecked(bool(on))
        finally:
            switch.blockSignals(was_blocked)

    def _set_light_sensor(self, on):
        """自动调整亮度（光感）开关。

        这个开关有**两份状态**，必须都写：
        - Settings.Global 的 `tv_picture_light_sensor` 是 MiBackLightManager 真正
          监听的（功能立即生效）；
        - MTK 侧的 `g_video__light_sensor_switch` 才是设置菜单显示的值。
        只写前者功能会生效，但菜单显示不同步。

        注意这只是**结果状态等价**，不是过程等价：照抄的是某一次拨动的写入快照，
        没有走 App 层的 setLightSensor() 实时判断，也不触发菜单的埋点上报。

        菜单手拨「开」还会顺带写三个 DBC（动态背光）的值。本机未启用这套功能
        （没有 mitv.settings.backlight.dbc 功能位），那三个写入的效果**未经验证**，
        所以这里不写。

        两处偏离本模块其他 JNI 写入的惯例，都是有意的：
        - `isUpdate` 传 1（其他处用默认的 3），这是实测手拨菜单抓到的值；
        - 不跟 `refresh_pq()`，光感由 ContentObserver 立即生效，菜单路径里没有这一步。
        """
        if not self.check_connection():
            prev = getattr(self, "current_vals", {}).get("tv_picture_light_sensor")
            self._sync_light_sensor_switch(
                str(prev).strip() == "1" if prev is not None else not bool(on)
            )
            return
        on = bool(on)
        self._mark_adb_busy(2.5)
        previous = self._take_control_previous("tv_picture_light_sensor")
        value = 1 if on else 0
        message = f"自动调整亮度: {'开' if on else '关'}"

        def operation():
            # settings put 必须由 adb shell 执行（shell 持有 WRITE_SECURE_SETTINGS）；
            # 塞进 service call TvService 会被 tvservice 的 uid 静默拒绝 —— 所以这两条
            # 是两次独立调用，不要"优化"成一条 TvService 命令。
            with self.adb.transaction():
                self.adb.jni_set("g_video__light_sensor_switch", value, upd=1, check=True)
                self.adb.put("tv_picture_light_sensor", str(value), check=True)

        def success():
            self._note_picture_change()
            self.log(message)
            self.current_vals["tv_picture_light_sensor"] = value
            self.current_vals["g_video__light_sensor_switch"] = value
            self._sync_light_sensor_switch(on)

        def failure():
            self._restore_control_state("tv_picture_light_sensor", previous)
            if previous is None:
                self.current_vals.pop("g_video__light_sensor_switch", None)
                self._sync_light_sensor_switch(not on)

        self._run_adb_action("自动调整亮度", operation, success, failure)

    # ===== 预设：应用与恢复 =====

    def _preset_suppress_seconds(self):
        """应用预设期间压制自动动作的时长估计。

        真正的串行保证来自 `adb.transaction()`：整批写入在一个事务里跑完，其它
        ADB 动作（HDR 记忆 apply、快捷循环）只能等锁。这个时间窗是用来劝阻**新
        排程**的，宁可给宽一点，也别让自动纠正插进批次中间。
        """
        return min(20.0, 4.0 + 0.9 * len(PICTURE_ITEMS))

    def _preset_foreground(self):
        """窗口是否在前台可见。收进托盘或最小化时算"后台服务"。"""
        return bool(self.isVisible()) and not self.isMinimized()

    def _show_preset_switching_overlay(self):
        """全窗口遮罩 + 转圈，挡住切换期间的误操作。

        挂在主窗口上而不是某一页 —— 切预设会连带改画面模式等，用户此刻可能
        停在任意页面上。窗口在后台时不显示（看不见，也没有挡住的意义），改由
        悬浮窗提示。

        遮罩是**窗口特性**：宿主若不是 QWidget（单元测试里的轻量假宿主）
        就直接跳过，不为了测试方便去给生产代码加一堆 getattr 兜底。
        """
        if not isinstance(self, QWidget):
            return
        self._hide_preset_switching_overlay()
        if not self._preset_foreground():
            osd = getattr(self, "osd", None)
            if osd is not None:
                osd.show_hud("正在切换预设", "请稍候")
            return

        overlay = QWidget(self)
        overlay.setObjectName("_preset_overlay")
        overlay.setStyleSheet("background-color: rgba(0, 0, 0, 120);")
        overlay.setGeometry(self.rect())

        column = QVBoxLayout(overlay)
        column.setAlignment(Qt.AlignmentFlag.AlignCenter)
        column.setSpacing(14)
        column.addWidget(LoadingSpinner(overlay), 0, Qt.AlignmentFlag.AlignHCenter)
        label = BodyLabel("正在切换预设...", overlay)
        label.setStyleSheet("color: white; font-size: 16px; background: transparent;")
        label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        column.addWidget(label, 0, Qt.AlignmentFlag.AlignCenter)

        global _preset_overlay_filter
        if _preset_overlay_filter is None:
            _preset_overlay_filter = OverlayResizeFilter("_preset_overlay")
        self.installEventFilter(_preset_overlay_filter)

        overlay.show()
        overlay.raise_()

    def _hide_preset_switching_overlay(self):
        if not isinstance(self, QWidget):
            return
        for child in self.findChildren(QWidget, "_preset_overlay"):
            child.hide()
            child.deleteLater()

    def _apply_picture_values(self, values, label, before_apply=None,
                              on_finished=None, quiet=False, options=None,
                              is_hdr=None, manual_token=None):
        """把一组画面值按固定顺序写进设备（预设应用与快照恢复共用）。

        `before_apply(snapshot)` 非 None 时，表示这是一次"覆盖式"应用：会先在
        同一个事务里读一份当前值快照并交给回调落盘，供之后撤销。

        `quiet=True` 供自动任务使用：未连接时静默放弃，不弹「未连接显示器」对话框
        （那是给用户手动操作准备的提示，定时器不该弹窗）。

        全程压制 HDR/SDR 记忆的自动纠正 —— 否则它会把自己的写入当成用户选择记下来，
        甚至在批次中途插进来改精密控光。
        """
        if quiet:
            if not getattr(self, "adb_connected", False):
                self.log(f"{label} 已跳过：未连接显示器")
                return
        elif not self.check_connection():
            return
        effective_is_hdr = (
            self._current_hdr_signal_state() if is_hdr is None else bool(is_hdr)
        )
        seconds = self._preset_suppress_seconds()
        preset_busy_deadline = time.monotonic() + seconds
        self._preset_apply_busy_deadline = preset_busy_deadline
        self._mark_adb_busy(seconds)
        self._suppress_display_change_refresh(seconds)
        self._local_dimming_memory_suppress_until = preset_busy_deadline
        cancel_follow = getattr(self, "_cancel_pending_hdr_mode_follow", None)
        if callable(cancel_follow):
            cancel_follow()
        cancel_slot = getattr(self, "_cancel_pending_hdr_preset_slot", None)
        if callable(cancel_slot):
            cancel_slot()
        sync_timer = getattr(self, "_preset_sync_timer", None)
        if sync_timer is not None and callable(getattr(sync_timer, "stop", None)):
            sync_timer.stop()
        self._preset_sync_dirty = False
        self._show_preset_switching_overlay()
        outcome = {}

        def operation():
            with self.adb.transaction():
                if not self._manual_320_token_is_current(manual_token):
                    return
                if before_apply is not None:
                    before_apply(self._read_picture_values())
                if not self._manual_320_token_is_current(manual_token):
                    return
                outcome["result"] = apply_preset(
                    self.adb,
                    values,
                    options=options,
                    is_hdr=effective_is_hdr,
                )

        def success():
            self._release_preset_apply_guards(preset_busy_deadline)
            self._hide_preset_switching_overlay()
            result = outcome.get("result")
            if result is None or not self._manual_320_token_is_current(manual_token):
                if on_finished:
                    on_finished(None)
                return
            self.log(f"{label}：{result.summary()}")
            for name, reason in result.skipped:
                emit_detail_log(self, f"  · 跳过 {name}（{reason}）")
            for name, error in result.failed:
                self.log(f"  · 失败 {name}：{error}")
            failed_keys = set()
            for name, _error in result.failed:
                failed_keys.update(_PRESET_LABEL_KEYS.get(name, ()))
            skipped_keys = set()
            for name, _reason in result.skipped:
                skipped_keys.update(_PRESET_LABEL_KEYS.get(name, ()))
            applied_values = {
                k: v for k, v in values.items()
                if k not in failed_keys and k not in skipped_keys
            }
            if "picture_mode" in applied_values:
                routed_mode = resolve_preset_picture_mode(
                    values,
                    is_hdr=effective_is_hdr,
                )
                if routed_mode is not None:
                    applied_values["picture_mode"] = routed_mode
            self.current_vals.update(applied_values)
            if "picture_mode" in applied_values:
                self.current_vals.pop("picture_preset_scenario", None)
                self._record_stable_primary_picture_mode(
                    applied_values["picture_mode"],
                    hdr_state=effective_is_hdr,
                )
            if SOUND_OUTPUT_SETTINGS_KEY in applied_values:
                sound_val = normalize_sound_output_value(applied_values[SOUND_OUTPUT_SETTINGS_KEY])
                if sound_val is not None:
                    self.current_vals[SOUND_OUTPUT_SETTINGS_KEY] = sound_val
                    sound_label = getattr(self, "sound_output_label", None)
                    if sound_label is not None:
                        sound_label.setText(format_sound_output_label(sound_val))
            audio_updates = {
                key: applied_values[key]
                for key in ("volume_music_speaker", "media_muted")
                if key in applied_values
            }
            if audio_updates:
                values_signal = getattr(self, "values_signal", None)
                if values_signal is not None:
                    values_signal.emit(audio_updates)
            self._page_loaded.discard("picturePage")
            # 预设现已涵盖游戏、音频与屏幕灯设置，应用后需同步回读全部相关页面
            self._page_loaded.discard("gamePage")
            self._page_loaded.discard("sourcePage")
            self._page_loaded.discard("lightPage")
            # 等设备把整批写入消化完再回读 —— 兼作"写入是否真的落下去"的校验，
            # 使用单一防抖定时器，连续切换预设只执行最后一次回读。
            self._schedule_preset_verify(1800)
            if on_finished:
                on_finished(result)

        def failure(error=""):
            self._release_preset_apply_guards(preset_busy_deadline)
            self._hide_preset_switching_overlay()
            self.log(f"{label} 失败：{error}")
            if on_finished:
                on_finished(None)

        self._run_adb_action(label, operation, success, failure)

    def _release_preset_apply_guards(self, busy_deadline):
        """预设批次结束后立即释放 20s 通道忙碌锁，并将事件压制收敛到短暂稳定期。"""
        if getattr(self, "_preset_apply_busy_deadline", 0.0) != busy_deadline:
            return
        if getattr(self, "_adb_busy_until", 0.0) <= busy_deadline + 0.05:
            self._adb_busy_until = 0.0
        now = time.monotonic()
        self._local_dimming_memory_suppress_until = min(
            getattr(self, "_local_dimming_memory_suppress_until", 0.0),
            now + 2.5,
        )
        self._display_change_refresh_suppress_until = min(
            getattr(self, "_display_change_refresh_suppress_until", 0.0),
            now + 2.5,
        )

    def _schedule_preset_verify(self, delay_ms=1800):
        """单例防抖排程预设应用后的页面回读。"""
        timer = getattr(self, "_preset_verify_timer", None)
        if timer is not None:
            timer.start(delay_ms)
        else:
            QTimer.singleShot(delay_ms, self._verify_after_preset_apply)

    def _verify_after_preset_apply(self):
        """应用后回读一次并刷新界面。"""
        if getattr(self, "_cleanup_done", False) or not getattr(self, "adb_connected", False):
            return
        if self._adb_channel_busy():
            self._schedule_preset_verify(800)
            return
        self._refresh_pages(("picturePage", "gamePage", "sourcePage", "lightPage"), force=True)

    def _store_preset_snapshot(self, values, source, *, is_hdr=None):
        """保存「无预设」基线快照，按当前 SDR/HDR 信号态对称更新对应槽位并保留另一槽位。"""
        values = values if isinstance(values, dict) else {}
        if is_hdr is not None:
            in_hdr = bool(is_hdr)
        elif isinstance(getattr(self, "_hdr_windows_state", None), bool):
            in_hdr = self._hdr_windows_state
        elif "picture_mode" in values:
            in_hdr = is_hdr_tone_mapping_picture_mode(values.get("picture_mode"))
        else:
            in_hdr = False

        existing = load_settings().get("preset_snapshot")
        existing = existing if isinstance(existing, dict) else {}
        prev_sdr_pic, _ = split_preset_values(existing.get("values") or {})
        prev_hdr_pic = filter_hdr_picture_values(existing.get("hdr_values") or {})
        if (
            prev_sdr_pic
            and not prev_hdr_pic
            and is_hdr_tone_mapping_picture_mode(prev_sdr_pic.get("picture_mode"))
        ):
            prev_hdr_pic = prev_sdr_pic
            prev_sdr_pic = {}

        pic_vals, shared_vals = split_preset_values(values)
        if in_hdr:
            snap_values = {**prev_sdr_pic, **shared_vals}
            snap_hdr_values = pic_vals
        else:
            snap_values = {**shared_vals, **pic_vals}
            snap_hdr_values = prev_hdr_pic

        snapshot_payload = {
            "source": source,
            "values": snap_values,
            "at": time.strftime("%Y-%m-%d %H:%M:%S"),
        }
        if snap_hdr_values:
            snapshot_payload["hdr_values"] = snap_hdr_values
        return update_settings({"preset_snapshot": snapshot_payload})

    def active_preset_id(self):
        """当前正在使用的预设 id；None 表示「无预设」。"""
        return load_settings().get("active_preset_id")

    def memories_suspended_by_preset(self):
        """有预设生效时，两个「记忆」暂停。

        它们存在的理由是「没有预设时，用户没法为另一种状态预先存一套值」——
        而预设正是那套预先存好的值。两者都在管同一件事，同时生效必然打架
        （HDR 记忆会去写精密控光覆盖预设，且那个写入不会被预设吸收，
        结果是设备值、画面页值、预设值三方不一致）。
        """
        return bool(self.active_preset_id())

    def _refresh_preset_views(self):
        """预设卡片与画面页的「当前预设」提示一起刷新。"""
        if hasattr(self, "_preset_sync"):
            self._preset_sync()
        if hasattr(self, "_update_preset_banner"):
            self._update_preset_banner()

    def _goto_preset_page(self):
        page = getattr(self, "preset_page", None)
        if page is not None and hasattr(self, "stackedWidget"):
            self.stackedWidget.setCurrentWidget(page)

    def _invoke_apply_picture_values(self, *args, is_hdr=None, **kwargs):
        """调用 `_apply_picture_values`，仅在目标签名支持时传入扩展关键字参数（兼容轻量测试替身）。"""
        fn = self._apply_picture_values
        try:
            params = inspect.signature(fn).parameters
            accepts_var_kw = any(
                p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values()
            )
        except (TypeError, ValueError):
            params = None
            accepts_var_kw = True
        if is_hdr is not None and (accepts_var_kw or (params is not None and "is_hdr" in params)):
            kwargs["is_hdr"] = is_hdr
        if "options" in kwargs and not accepts_var_kw and params is not None and "options" not in params:
            kwargs.pop("options")
        if not accepts_var_kw and params is not None and 'manual_token' not in params:
            kwargs.pop('manual_token', None)
        return fn(*args, **kwargs)

    def _program320_baseline(self):
        # 设备事务可能先于主线程收到完成信号，此时必须直接读取已落盘的记录。
        controller = getattr(self, '_program320_controller', None)
        journal = getattr(controller, 'journal', None)
        if journal is not None:
            record = journal.record
            return int(record['before_raw']) - 2 if record else None
        return getattr(self, '_pl_before_mode', None)

    def _begin_manual_320(self, on):
        controller = getattr(self, "_program320_controller", None)
        if controller is not None:
            return controller.begin_manual(bool(on))
        self._mode_320_intent_seq = getattr(self, "_mode_320_intent_seq", 0) + 1
        return self._mode_320_intent_seq

    def _manual_320_token_is_current(self, token):
        return token is None or token == getattr(self, "_mode_320_intent_seq", 0)

    def _end_manual_320(self, token):
        controller = getattr(self, "_program320_controller", None)
        if controller is not None and token is not None:
            controller.end_manual(token)

    def _invoke_manual_preset_values(self, values, *args, **kwargs):
        """只为实际包含 320Hz 目标的人工预设应用登记交接。"""
        if "mode_320" not in values:
            return self._invoke_apply_picture_values(values, *args, **kwargs)
        try:
            token = self._begin_manual_320(int(values["mode_320"]) == 1)
        except Exception as exc:
            self.log(f"320Hz 手动交接失败，操作已取消：{exc}")
            return
        ended = False

        def end_manual():
            nonlocal ended
            if not ended:
                ended = True
                self._end_manual_320(token)

        on_finished = kwargs.get("on_finished")

        def finished(result):
            try:
                if on_finished is not None:
                    on_finished(result)
            finally:
                end_manual()

        kwargs["on_finished"] = finished
        kwargs['manual_token'] = token
        try:
            if getattr(self, "_cleanup_done", False) or not self.check_connection():
                end_manual()
                return
            return self._invoke_apply_picture_values(values, *args, **kwargs)
        except Exception:
            end_manual()
            raise

    @staticmethod
    def _preset_has_slot_picture(preset, *, is_hdr, options=None):
        """判断预设在指定 SDR/HDR 信号态下是否存有完整画面参数槽位。"""
        if not isinstance(preset, dict):
            return False
        opts = normalize_preset_options(options if options is not None else preset.get("options"))
        if not opts.get("picture", True):
            return False
        sdr_pic, _ = split_preset_values(
            filter_values_by_preset_options(preset.get("values") or {}, opts)
        )
        hdr_pic = filter_hdr_picture_values(preset.get("hdr_values") or {}, opts)
        legacy_hdr_in_values = (
            bool(sdr_pic)
            and not hdr_pic
            and is_hdr_tone_mapping_picture_mode(sdr_pic.get("picture_mode"))
        )
        if is_hdr:
            return bool(hdr_pic) or legacy_hdr_in_values
        return bool(sdr_pic) and not legacy_hdr_in_values

    def apply_preset_by_id(self, preset_id):
        """套用一个预设，并把它记为「当前预设」。"""
        preset = find_preset(load_settings().get("presets") or [], preset_id)
        if preset is None:
            self.log("预设不存在或已被删除")
            return
        effective_is_hdr = self._current_hdr_signal_state()
        options = preset.get("options")
        opts = normalize_preset_options(options)
        values = compose_preset_values(preset, is_hdr=effective_is_hdr, options=options)
        name = preset.get("name") or preset_id
        slot_has_picture = self._preset_has_slot_picture(
            preset, is_hdr=effective_is_hdr, options=options
        )
        missing = missing_keys(values, options=options) if slot_has_picture else []
        if missing:
            emit_detail_log(self, f"预设「{name}」缺 {len(missing)} 项（{'、'.join(missing)}），只应用已有的项")
        # 只有从「无预设」切进预设时才更新那份值 —— 预设之间互切不该覆盖它，
        # 否则「无预设」就不再是"套预设之前"的那套设置了。
        active_id = self.active_preset_id()
        leaving_baseline = not active_id
        pending_sync_preset_id = (
            active_id
            if active_id and active_id != preset_id and self._has_pending_preset_sync()
            else None
        )

        def remember(snapshot):
            if leaving_baseline:
                before_mode = self._program320_baseline()
                if before_mode is not None:
                    snapshot = project_mode_320(snapshot, True, before_mode)
                self._store_preset_snapshot(snapshot, name)
            elif pending_sync_preset_id:
                try:
                    if self._program320_baseline() is not None:
                        prev = find_preset(load_settings().get("presets") or [], pending_sync_preset_id)
                        prev_values = (prev or {}).get("values") or {}
                        snapshot = project_mode_320(snapshot, "mode_320" in prev_values, prev_values.get("mode_320"))
                    self._flush_pending_preset_sync_with_snapshot(
                        pending_sync_preset_id,
                        snapshot,
                        is_hdr=effective_is_hdr,
                    )
                except Exception as exc:
                    emit_detail_log(
                        self,
                        f"切换预设前保存「{pending_sync_preset_id}」待同步改动失败：{exc}",
                    )

        def finished(result):
            if result is None:
                return
            update_settings({"active_preset_id": preset_id})
            self._refresh_preset_views()

        apply_options = options
        if opts.get("picture", True) and not slot_has_picture and not any(
            is_picture_setting_key(key) for key in values
        ):
            apply_options = {**opts, "picture": False}
        extra = (
            {"options": apply_options}
            if apply_options is not None and not all(normalize_preset_options(apply_options).values())
            else {}
        )
        self._invoke_manual_preset_values(
            values,
            f"应用预设「{name}」",
            before_apply=remember,
            on_finished=finished,
            is_hdr=effective_is_hdr,
            **extra,
        )

    def restore_preset_snapshot(self):
        """退回「无预设」：有快照时按当前 SDR/HDR 信号态还原对应槽位，无快照时直接退出当前预设。"""
        active_id = self.active_preset_id()
        pending_sync_preset_id = (
            active_id
            if active_id and self._has_pending_preset_sync()
            else None
        )
        sync_timer = getattr(self, "_preset_sync_timer", None)
        if sync_timer is not None and callable(getattr(sync_timer, "stop", None)):
            sync_timer.stop()
        self._preset_sync_dirty = False
        cancel_slot = getattr(self, "_cancel_pending_hdr_preset_slot", None)
        if callable(cancel_slot):
            cancel_slot()
        snapshot = load_settings().get("preset_snapshot")
        has_any = isinstance(snapshot, dict) and (
            bool(snapshot.get("values")) or bool(snapshot.get("hdr_values"))
        )
        if not has_any:
            if active_id:
                update_settings({"active_preset_id": None})
                self.log("已退出当前预设，切回「无预设」")
                self._refresh_preset_views()
                sync_ld = getattr(self, "_sync_ld_device_suspended", None)
                if callable(sync_ld):
                    sync_ld()
                return
            self.log("还没有可退回的状态")
            return

        effective_is_hdr = self._current_hdr_signal_state()
        restore_values = compose_preset_values(snapshot, is_hdr=effective_is_hdr)
        if not restore_values:
            if active_id:
                update_settings({"active_preset_id": None})
                self.log("已退出当前预设，切回「无预设」")
                self._refresh_preset_views()
                sync_ld = getattr(self, "_sync_ld_device_suspended", None)
                if callable(sync_ld):
                    sync_ld()
                return
            self.log("还没有可退回的状态")
            return

        before_apply = None
        if pending_sync_preset_id:
            def before_apply(live_snapshot):
                try:
                    if self._program320_baseline() is not None:
                        prev = find_preset(load_settings().get("presets") or [], pending_sync_preset_id)
                        prev_values = (prev or {}).get("values") or {}
                        live_snapshot = project_mode_320(live_snapshot, "mode_320" in prev_values, prev_values.get("mode_320"))
                    self._flush_pending_preset_sync_with_snapshot(
                        pending_sync_preset_id,
                        live_snapshot,
                        is_hdr=effective_is_hdr,
                    )
                except Exception as exc:
                    emit_detail_log(
                        self,
                        f"退回「无预设」前保存「{pending_sync_preset_id}」待同步改动失败：{exc}",
                    )

        def finished(result):
            if result is None:
                return
            update_settings({"active_preset_id": None})
            self._refresh_preset_views()
            sync_ld = getattr(self, "_sync_ld_device_suspended", None)
            if callable(sync_ld):
                sync_ld()

        extra = {}
        if not any(is_picture_setting_key(key) for key in restore_values):
            extra["options"] = {**default_preset_options(), "picture": False}
        self._invoke_manual_preset_values(
            restore_values,
            "恢复为「无预设」",
            before_apply=before_apply,
            on_finished=finished,
            is_hdr=effective_is_hdr,
            **extra,
        )

    def has_preset_snapshot(self):
        snapshot = load_settings().get("preset_snapshot")
        return bool(
            isinstance(snapshot, dict)
            and (snapshot.get("values") or snapshot.get("hdr_values"))
        )

    def delete_preset_by_id(self, preset_id):
        """删除指定预设；若删除的是当前生效预设，立即退回「无预设」并在已连接且有快照时还原设备。"""
        settings = load_settings()
        raw_presets = settings.get("presets")
        presets_list = raw_presets if isinstance(raw_presets, list) else []
        preset = find_preset(presets_list, preset_id)
        if preset is None:
            return False
        name = preset.get("name") or preset_id
        was_active = self.active_preset_id() == preset_id
        if was_active:
            sync_timer = getattr(self, "_preset_sync_timer", None)
            if sync_timer is not None and callable(getattr(sync_timer, "stop", None)):
                sync_timer.stop()
            self._preset_sync_dirty = False
            cancel_slot = getattr(self, "_cancel_pending_hdr_preset_slot", None)
            if callable(cancel_slot):
                cancel_slot()
        presets = [
            item for item in presets_list
            if not (isinstance(item, dict) and item.get("id") == preset_id)
        ]
        tray_ids = [
            item for item in normalize_tray_preset_ids(settings.get("tray_presets"), presets)
            if item != preset_id
        ]
        changes = {"presets": presets, "tray_presets": tray_ids}
        if was_active:
            changes["active_preset_id"] = None
        update_settings(changes)
        self.log(f"已删除预设「{name}」")
        self._refresh_preset_views()
        if was_active:
            sync_ld = getattr(self, "_sync_ld_device_suspended", None)
            if callable(sync_ld):
                sync_ld()
            if self.has_preset_snapshot() and getattr(self, "adb_connected", False):
                self.restore_preset_snapshot()
        return True

    # ===== 改动自动写回当前预设 =====

    def _has_pending_preset_sync(self):
        """当前是否存在尚未落盘的预设改动（去抖定时器未触发或脏标记未清）。"""
        if getattr(self, "_preset_sync_dirty", False):
            return True
        sync_timer = getattr(self, "_preset_sync_timer", None)
        is_active = getattr(sync_timer, "isActive", None)
        return bool(callable(is_active) and is_active())

    @staticmethod
    def _preset_has_saved_group_keys(preset, group_id):
        """判断预设中是否已存有指定功能大项的键值（含 HDR 画面槽位）。"""
        if not isinstance(preset, dict):
            return False
        values = preset.get("values") or {}
        if any(setting_option_group(key) == group_id for key in values):
            return True
        if group_id == "picture":
            hdr_values = preset.get("hdr_values") or {}
            if any(is_picture_setting_key(key) for key in hdr_values):
                return True
        return False

    def _flush_pending_preset_sync_with_snapshot(self, preset_id, snapshot_values, *, is_hdr=None):
        """将一份设备快照按预设选项与 SDR/HDR 槽位规则写回指定预设。

        仅更新已启用大项对应的键值，保留未启用大项此前保存的值（含 SDR/HDR 画面槽位）。
        返回 True 表示预设内容有变更并已落盘，False 表示无需写入或未找到预设。
        """
        self._preset_sync_dirty = False
        if not preset_id or not isinstance(snapshot_values, dict) or not snapshot_values:
            return False
        presets = load_settings().get("presets") or []
        preset = find_preset(presets, preset_id)
        if preset is None:
            return False
        opts = normalize_preset_options(preset.get("options"))
        filtered = filter_values_by_preset_options(snapshot_values, opts)
        if is_hdr is not None:
            in_hdr = bool(is_hdr)
        else:
            win_state = getattr(self, "_hdr_windows_state", None)
            if isinstance(win_state, bool):
                in_hdr = win_state
            elif "picture_mode" in snapshot_values:
                in_hdr = is_hdr_tone_mapping_picture_mode(snapshot_values.get("picture_mode"))
            else:
                in_hdr = False

        enabled_pic_vals, enabled_shared_vals = split_preset_values(filtered)
        prev_values = dict(preset.get("values") or {})
        prev_hdr_values = dict(preset.get("hdr_values") or {})

        preserved_disabled_values = {
            key: val for key, val in prev_values.items()
            if not opts.get(setting_option_group(key), True)
        }
        prev_enabled_values = {
            key: val for key, val in prev_values.items()
            if opts.get(setting_option_group(key), True)
        }
        prev_enabled_sdr_pic, _prev_enabled_shared = split_preset_values(prev_enabled_values)

        if not opts.get("picture", True):
            new_values = {**preserved_disabled_values, **enabled_shared_vals}
            new_hdr_values = dict(prev_hdr_values)
        elif in_hdr:
            if (
                prev_enabled_sdr_pic
                and not prev_hdr_values
                and is_hdr_tone_mapping_picture_mode(prev_enabled_sdr_pic.get("picture_mode"))
            ):
                prev_enabled_sdr_pic = {}
            new_values = {
                **preserved_disabled_values,
                **prev_enabled_sdr_pic,
                **enabled_shared_vals,
            }
            new_hdr_values = enabled_pic_vals
        else:
            new_values = {
                **preserved_disabled_values,
                **enabled_shared_vals,
                **enabled_pic_vals,
            }
            new_hdr_values = dict(prev_hdr_values)

        had_hdr_key = "hdr_values" in preset
        will_have_hdr_key = bool(new_hdr_values)
        if (
            prev_values == new_values
            and prev_hdr_values == new_hdr_values
            and had_hdr_key == will_have_hdr_key
        ):
            return False

        preset["values"] = new_values
        if new_hdr_values:
            preset["hdr_values"] = new_hdr_values
        else:
            preset.pop("hdr_values", None)
        update_settings({"presets": presets})

        name = preset.get("name") or preset_id
        if opts.get("picture", True) and in_hdr:
            self.log(f"已把当前设置保存进预设「{name}」（HDR）")
        elif opts.get("picture", True) and prev_hdr_values:
            self.log(f"已把当前设置保存进预设「{name}」（SDR）")
        else:
            self.log(f"已把当前设置保存进预设「{name}」")
        return True

    def _note_picture_change(self):
        """画面设置被改动后，把结果同步进当前预设。

        「无预设」时什么都不做 —— 那时改动就是改动本身，没有地方要存。
        """
        self._pl_edit_seq = getattr(self, "_pl_edit_seq", 0) + 1
        if not self.active_preset_id():
            return
        self._preset_sync_dirty = True
        timer = getattr(self, "_preset_sync_timer", None)
        if timer is not None:
            timer.start()      # 单发定时器，重复 start 会把触发时间往后推（去抖）

    def _sync_active_preset(self):
        """回读设备当前值并写进当前预设，让预设始终等于设备实际状态。"""
        preset_id = self.active_preset_id()
        if not preset_id:
            self._preset_sync_dirty = False
            return
        if getattr(self, "_cleanup_done", False) or not getattr(self, "adb_connected", False):
            return
        if self._adb_channel_busy() or getattr(self, "_preset_sync_inflight", False):
            timer = getattr(self, "_preset_sync_timer", None)
            if timer is not None:
                timer.start()
            return
        queued_gen = getattr(self, "_pl_lease_gen", 0)
        captured = {"edit_seq": getattr(self, "_pl_edit_seq", 0), "preset_id": preset_id}
        self._preset_sync_inflight = True

        def operation():
            with self.adb.transaction():
                captured["sample_gen"] = getattr(self, "_pl_lease_gen", 0)
                captured["values"] = self._read_picture_values()

        def retry_if_dirty():
            if getattr(self, "_preset_sync_dirty", False):
                timer = getattr(self, "_preset_sync_timer", None)
                if timer is not None:
                    timer.start()

        def success():
            self._preset_sync_inflight = False
            if not (
                captured.get("sample_gen") == queued_gen == getattr(self, "_pl_lease_gen", 0)
                and captured["edit_seq"] == getattr(self, "_pl_edit_seq", 0)
                and self.active_preset_id() == captured["preset_id"]
            ):
                retry_if_dirty()
                return
            values = captured.get("values") or {}
            if not values:
                retry_if_dirty()
                return
            if self._program320_baseline() is not None:
                prev = find_preset(load_settings().get("presets") or [], preset_id)
                prev_values = (prev or {}).get("values") or {}
                values = project_mode_320(values, "mode_320" in prev_values, prev_values.get("mode_320"))
            if self._flush_pending_preset_sync_with_snapshot(preset_id, values):
                self._refresh_preset_views()

        def failure():
            self._preset_sync_inflight = False
            retry_if_dirty()

        try:
            self._run_adb_action("保存到当前预设", operation, success, failure)
        except Exception:
            failure()
            raise

    # ===== 当前预设的展示与切换 =====

    def _update_preset_banner(self):
        """顶部指示条：当前有预设在用就显示，无预设则收起。

        它只表达状态，不带按钮 —— 改动是自动写回当前预设的，没有"保存"要做；
        想脱离预设就点卡片上的「无预设」。
        """
        banner = getattr(self, "_preset_banner", None)
        if banner is None:
            return
        preset = find_preset(load_settings().get("presets") or [],
                             self.active_preset_id() or "")
        if preset is None:
            banner.hide()
            return
        # 画面页那行「当前预设：X」撤掉了，那句「改动会自动保存进它」挪到这里 ——
        # 否则用户不知道改动去哪了
        name = preset.get("name") or preset.get("id")
        opts = normalize_preset_options(preset.get("options"))
        win_state = getattr(self, "_hdr_windows_state", None)
        if opts.get("picture", True) and isinstance(win_state, bool):
            hdr_slot = "HDR" if win_state else "SDR"
        else:
            hdr_slot = None
        set_name = banner.set_preset_name
        accepts_hdr_slot = False
        try:
            params = inspect.signature(set_name).parameters
            accepts_hdr_slot = "hdr_slot" in params or any(
                p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values()
            )
        except (TypeError, ValueError):
            accepts_hdr_slot = False
        if accepts_hdr_slot:
            set_name(name, hdr_slot=hdr_slot)
        else:
            set_name(name)
        banner.show_banner()

    def _goto_picture_page(self):
        page = getattr(self, "picture_page", None)
        if page is None or not hasattr(self, "stackedWidget"):
            return
        self.stackedWidget.setCurrentWidget(page)

    def update_preset_options(self, preset_id, options):
        """更新指定预设的大项范围：只改 options，不删除已保存的 values / hdr_values。"""
        presets = load_settings().get("presets") or []
        preset = find_preset(presets, preset_id)
        if preset is None:
            self.log("预设不存在或已被删除")
            return
        prev_options = normalize_preset_options(preset.get("options"))
        normalized = normalize_preset_options(options)
        preset["options"] = normalized
        update_settings({"presets": presets})
        if self.active_preset_id() == preset_id and not normalized.get("picture", True):
            cancel_slot = getattr(self, "_cancel_pending_hdr_preset_slot", None)
            if callable(cancel_slot):
                cancel_slot()
        self.log(f"已更新预设「{preset.get('name') or preset_id}」的保存选项")
        self._refresh_preset_views()
        if (
            self.active_preset_id() == preset_id
            and normalized != prev_options
            and getattr(self, "adb_connected", False)
        ):
            newly_enabled = [
                group_id
                for group_id, enabled in normalized.items()
                if enabled and not prev_options.get(group_id, True)
            ]
            if any(
                not self._preset_has_saved_group_keys(preset, group_id)
                for group_id in newly_enabled
            ):
                self._note_picture_change()

    def create_preset_from_current(self, name):
        """新建预设：以**当前设备设置**为内容创建，并立刻切为当前预设。

        没有"保存"按钮，所以创建必须在这一步完成；之后在各设置页的调整会通过
        自动保存继续写进它。
        """
        if not self.check_connection():
            return
        captured = {}

        def operation():
            with self.adb.transaction():
                captured["lease_gen"] = getattr(self, "_pl_lease_gen", 0)
                before_mode = self._program320_baseline()
                values = self._read_picture_values()
                captured["values"] = (
                    project_mode_320(values, True, before_mode)
                    if values and before_mode is not None else values
                )

        def success():
            values = captured.get("values") or {}
            if not values:
                self.log("没能读到当前设置，预设未创建")
                return
            if captured["lease_gen"] != getattr(self, "_pl_lease_gen", 0):
                self.log("显示模式切换中，请稍后再保存预设")
                return
            leaving_baseline = not self.active_preset_id()
            presets = load_settings().get("presets") or []
            final_name = unique_name(presets, name)
            created_id = new_id(presets, "preset")
            win_state = getattr(self, "_hdr_windows_state", None)
            if isinstance(win_state, bool):
                in_hdr = win_state
            elif "picture_mode" in values:
                in_hdr = is_hdr_tone_mapping_picture_mode(values.get("picture_mode"))
            else:
                in_hdr = self._current_hdr_signal_state()
            if in_hdr:
                pic_vals, shared_vals = split_preset_values(values)
                entry = {
                    "id": created_id,
                    "name": final_name,
                    "values": shared_vals,
                    "options": default_preset_options(),
                }
                if pic_vals:
                    entry["hdr_values"] = pic_vals
            else:
                entry = {
                    "id": created_id,
                    "name": final_name,
                    "values": values,
                    "options": default_preset_options(),
                }
            presets.append(entry)
            if leaving_baseline:
                self._store_preset_snapshot(dict(values), final_name, is_hdr=in_hdr)
            update_settings({"presets": presets, "active_preset_id": created_id})
            slot_suffix = "（HDR）" if in_hdr else ""
            self.log(f"已新建预设「{final_name}」{slot_suffix}，共 {len(values)} 项")
            self._refresh_preset_views()
            self._goto_picture_page()

        self._run_adb_action("新建预设", operation, success)


    # ===== 自动任务调度 =====

    def initialize_preset_features(self):
        self._auto_task_checking = False
        self._auto_task_active_id = None
        self._auto_task_waiting_id = None
        self._auto_task_deferred_id = None
        self._auto_task_timer = QTimer(self)
        self._auto_task_timer.setInterval(15000)
        self._auto_task_timer.timeout.connect(self._auto_task_tick)
        self._auto_task_timer.start()

        # 改动写回当前预设的去抖定时器：滑条松手到真正回读之间留一段，
        # 免得连点几个控件就来回读好几次设备。
        self._preset_sync_dirty = False
        self._preset_sync_inflight = False
        self._preset_sync_timer = QTimer(self)
        self._preset_sync_timer.setSingleShot(True)
        self._preset_sync_timer.setInterval(1200)
        self._preset_sync_timer.timeout.connect(self._sync_active_preset)

    def _auto_task_tick(self):
        """每 15s 看一次当前时刻该由哪个任务生效。

        未连接时**不放弃**：记下命中的任务待命，等连上后再看是否仍在该时间段内 ——
        还在就补执行，已经出了时间段就自然什么都不做（下一次 tick 命中为空）。
        """
        if getattr(self, "_cleanup_done", False) or getattr(self, "_windows_session_ending", False):
            return
        if self._program320_enabled() and (
            self._has_pending_preset_sync() or getattr(self, "_preset_sync_inflight", False)
        ):
            timer = getattr(self, '_preset_sync_timer', None)
            if (timer is not None and not timer.isActive() and self.adb_connected
                    and not getattr(self, '_preset_sync_inflight', False)):
                timer.start()
            return
        if self._auto_task_checking or self._adb_channel_busy():
            return
        self._auto_task_checking = True
        try:
            tasks = load_settings().get("auto_tasks") or []
            now = time.localtime()
            active = find_active_task(tasks, now.tm_hour * 60 + now.tm_min)
            active_id = active.get("id") if active else None
            if active_id == self._auto_task_active_id:
                return

            if active is None:
                finished = self._auto_task_active_id
                self._auto_task_waiting_id = None
                self._auto_task_deferred_id = None
                if finished:
                    self._end_auto_task(finished)
                return

            if not getattr(self, "adb_connected", False):
                if self._auto_task_waiting_id != active_id:
                    self._auto_task_waiting_id = active_id
                    self.log("自动任务的时段已到，但显示器未连接，等连上后再看是否仍在时段内")
                return

            if (active.get("options") or {}).get("defer_while_hdr") and self._scene_is_hdr():
                if self._auto_task_deferred_id != active_id:
                    self._auto_task_deferred_id = active_id
                    self.log("自动任务时段已到，但当前为杜比/HDR 场景，延迟至状态变化后生效")
                return

            self._auto_task_waiting_id = None
            self._auto_task_deferred_id = None
            self._start_auto_task(active, previous_task_id=self._auto_task_active_id)
        finally:
            self._auto_task_checking = False

    def _find_task(self, task_id):
        for task in load_settings().get("auto_tasks") or []:
            if isinstance(task, dict) and task.get("id") == task_id:
                return task
        return None

    def _scene_is_hdr(self):
        """当前是否杜比/HDR 场景：Windows HDR 开着或面板处于 HDR/Dolby 模式。"""
        if getattr(self, "_hdr_windows_state", None) is True:
            return True
        return is_hdr_tone_mapping_picture_mode(
            DisplayFeaturesMixin._active_picture_scene_mode(self))

    def _current_hdr_signal_state(self):
        """当前显示信号的 SDR/HDR 状态：优先采信 Windows HDR 状态，未知时回退当前面板场景。"""
        win_state = getattr(self, "_hdr_windows_state", None)
        if isinstance(win_state, bool):
            return win_state
        scene_checker = getattr(self, "_scene_is_hdr", None)
        if callable(scene_checker):
            return bool(scene_checker())
        return bool(DisplayFeaturesMixin._scene_is_hdr(self))

    def _start_auto_task(self, task, previous_task_id=None):
        preset_id = task.get("preset_id")
        window = f"（{task.get('start')}-{task.get('end')}）"
        effective_is_hdr = self._current_hdr_signal_state()
        if preset_id == BASELINE_PRESET_ID:
            # 「无预设」也能排任务：这段时间内不使用任何预设，退回套预设之前的值
            snapshot = load_settings().get("preset_snapshot")
            has_snap = isinstance(snapshot, dict) and (
                bool(snapshot.get("values")) or bool(snapshot.get("hdr_values"))
            )
            values = (
                compose_preset_values(snapshot, is_hdr=effective_is_hdr)
                if has_snap
                else {}
            )
            if not values:
                self.log(f"自动任务{window}要改用「无预设」，但还没有可退回的状态")
                return
            name = "无预设"
            label = "自动任务：改用无预设"
            target_active = None
            target_options = (
                {**default_preset_options(), "picture": False}
                if not any(is_picture_setting_key(key) for key in values)
                else None
            )
        else:
            preset = find_preset(load_settings().get("presets") or [], preset_id)
            if preset is None:
                self.log(f"自动任务{window}引用的预设已不存在")
                return
            target_options = preset.get("options")
            opts = normalize_preset_options(target_options)
            values = compose_preset_values(
                preset, is_hdr=effective_is_hdr, options=target_options
            )
            slot_has_picture = self._preset_has_slot_picture(
                preset, is_hdr=effective_is_hdr, options=target_options
            )
            if opts.get("picture", True) and not slot_has_picture and not any(
                is_picture_setting_key(key) for key in values
            ):
                target_options = {**opts, "picture": False}
            name = preset.get("name") or preset_id
            label = f"自动任务：{name}"
            target_active = preset_id
        if previous_task_id is None:
            self._pl_task_chain_strip_320 = self._program320_enabled()
        strip_now = getattr(self, "_pl_task_chain_strip_320", self._program320_enabled())
        self._pl_task_chain_strip_320 = strip_now
        values = strip_mode_320_values(values) if strip_now else dict(values)
        self.log(f"{label}{window}")
        task_id = task.get("id")
        prev_task = self._find_task(previous_task_id) if previous_task_id else None
        carried_snapshot = (
            prev_task.get("snapshot")
            if isinstance(prev_task, dict) and isinstance(prev_task.get("snapshot"), dict)
            else None
        )
        pending_snapshot = {}

        def remember(snapshot):
            # 快照先暂存，待应用成功后才落盘并覆盖前一个任务的槽位
            pending_snapshot["value"] = {
                "values": strip_mode_320_values(snapshot) if strip_now else dict(snapshot),
                "at": time.strftime("%Y-%m-%d %H:%M:%S"),
                "active_preset_id": self.active_preset_id(),
            }

        def finished(result):
            if result is None:
                return
            snapshot_to_store = carried_snapshot or pending_snapshot.get("value")
            if snapshot_to_store is not None:
                snapshot_to_store = dict(snapshot_to_store)
                snapshot_values = snapshot_to_store.get("values") or {}
                snapshot_to_store["values"] = (
                    strip_mode_320_values(snapshot_values) if strip_now else dict(snapshot_values)
                )
            tasks = load_settings().get("auto_tasks") or []
            for item in tasks:
                if not isinstance(item, dict):
                    continue
                if item.get("id") == task_id and snapshot_to_store is not None:
                    item["snapshot"] = snapshot_to_store
                elif previous_task_id and item.get("id") == previous_task_id:
                    item["snapshot"] = None
            update_settings({"auto_tasks": tasks, "active_preset_id": target_active})
            self._auto_task_active_id = task_id
            if hasattr(self, "_refresh_preset_views"):
                self._refresh_preset_views()

        extra = (
            {"options": target_options}
            if target_options is not None and not all(normalize_preset_options(target_options).values())
            else {}
        )
        self._invoke_apply_picture_values(
            values,
            label,
            before_apply=None if carried_snapshot is not None else remember,
            on_finished=finished,
            quiet=True,
            is_hdr=effective_is_hdr,
            **extra,
        )

    def _clear_task_snapshot(self, task_id):
        tasks = load_settings().get("auto_tasks") or []
        for item in tasks:
            if isinstance(item, dict) and item.get("id") == task_id:
                item["snapshot"] = None
        update_settings({"auto_tasks": tasks})

    def _end_auto_task(self, task_id):
        if not getattr(self, "adb_connected", False):
            return
        task = self._find_task(task_id)
        snapshot = task.get("snapshot") if isinstance(task, dict) else None
        values = snapshot.get("values") if isinstance(snapshot, dict) else None
        strip_restore = getattr(self, "_pl_task_chain_strip_320", self._program320_enabled())
        if values:
            values = strip_mode_320_values(values) if strip_restore else dict(values)
        if not values:
            self.log("自动任务时段结束，但没有记录到可还原的快照")
            self._clear_task_snapshot(task_id)
            self._auto_task_active_id = None
            if hasattr(self, "_pl_task_chain_strip_320"):
                del self._pl_task_chain_strip_320
            return
        self.log("自动任务时段结束，正在还原之前的设置")
        prior_active = snapshot.get("active_preset_id")

        def finished(result):
            if result is None:
                return
            # 仅在还原成功后清空任务快照与活动态，并还原"当前预设"
            self._clear_task_snapshot(task_id)
            self._auto_task_active_id = None
            if hasattr(self, "_pl_task_chain_strip_320"):
                del self._pl_task_chain_strip_320
            update_settings({"active_preset_id": prior_active})
            self._refresh_preset_views()

        # 不动 preset_snapshot —— 那是"手动应用预设"的撤销槽，自动任务不该覆盖它。
        self._apply_picture_values(values, "自动任务结束：还原设置", quiet=True,
                                   on_finished=finished)

    def _program320_enabled(self):
        controller = getattr(self, "_program320_controller", None)
        config = getattr(controller, "config", None)
        if not isinstance(config, dict):
            config = load_settings().get("program_320") or {}
        return bool(config.get("enabled"))

    def trigger_adjust_hotkey(self, rule):
        if not getattr(self, "adb_connected", False):
            return
        if not isinstance(rule, dict):
            return

        param = rule.get("param")
        cfg = ADJUSTABLE_HOTKEY_PARAMS.get(param)
        if not cfg:
            return

        setting = cfg["setting"]
        resolve_settings = [setting]
        if cfg.get("color_gain"):
            resolve_settings = ["picture_red_gain", "picture_green_gain", "picture_blue_gain"]
        missing_settings = [key for key in resolve_settings if key not in self.current_vals]
        if missing_settings:
            if param in self._adjust_hotkey_resolving:
                return
            self._adjust_hotkey_resolving.add(param)
            result = {}

            def operation():
                with self.adb.transaction():
                    for key in missing_settings:
                        result[key] = self.query_setting_or_jni(key, check=True)

            def success():
                self._adjust_hotkey_resolving.discard(param)
                self.current_vals.update(result)
                self.trigger_adjust_hotkey(rule)

            def failure():
                self._adjust_hotkey_resolving.discard(param)

            self._run_adb_action(f"读取{cfg['label']}", operation, success, failure)
            return

        direction = rule.get("direction", "increase")
        try:
            step = abs(int(rule.get("step", cfg.get("step", 1))))
        except Exception:
            step = cfg.get("step", 1)
        if step <= 0:
            step = cfg.get("step", 1)

        pending = self._adjust_hotkey_pending.get(param, {})
        curr_val = pending.get("value", self._get_adjustable_display_value(cfg))
        delta = step if direction == "increase" else -step
        next_val = max(cfg["min"], min(cfg["max"], curr_val + delta))

        # 这里**不**单独弹一次提示：紧接着的 _stage_adjustable_display_value
        # 会用同样的文案再弹一次（并且带上倒计时条）。以前两处都弹，等于每按
        # 一次调节快捷键都多做一轮无谓的窗口操作。
        try:
            self._stage_adjustable_display_value(param, cfg, next_val)
        except Exception as e:
            self.log(f"可调快捷键执行失败: {e}")

    def _stage_adjustable_display_value(self, param, cfg, value, show_hud=True, min_delay=0.0):
        """暂存一次数值调整并去抖提交。

        show_hud=False 用于托盘滑块——菜单里已经内联显示数值，再弹悬浮窗是重复。
        """
        setting = cfg["setting"]
        raw_value = value - int(cfg.get("ui_offset", 0))

        if cfg.get("screen_light"):
            stage_vals = {setting: raw_value}
        elif cfg.get("color_gain"):
            stage_vals = {setting: value}
        else:
            settings_keys = cfg.get("settings", [setting])
            stage_vals = {k: value for k in settings_keys}

        existing = self._adjust_hotkey_pending.get(param)
        if existing and "originals" in existing:
            originals = existing["originals"]
        else:
            originals = {
                k: (self.current_vals.get(k) if k in self.current_vals else None)
                for k in stage_vals
            }

        self.current_vals.update(stage_vals)
        self.values_signal.emit({setting: stage_vals[setting]})

        self._adjust_hotkey_pending[param] = {
            "cfg": cfg,
            "value": value,
            "originals": originals,
        }

        delay = max(float(min_delay or 0.0), float(self.effective_hotkey_delay()))
        if show_hud and getattr(self, "osd", None):
            label = cfg.get("label", param)
            self.osd.show_hud(label, str(value), countdown=delay or None)

        timer = self._adjust_hotkey_timers.get(param)
        if timer is None:
            timer = QTimer(self)
            timer.setSingleShot(True)
            timer.timeout.connect(lambda p=param: self._commit_pending_adjustment(p))
            self._adjust_hotkey_timers[param] = timer
        timer.stop()
        if delay <= 0:
            self._commit_pending_adjustment(param)
            return
        timer.setInterval(int(delay * 1000))
        timer.start()

    def _revert_staged_adjustment(self, originals):
        restored_emit = {}
        for k, orig in originals.items():
            if orig is None:
                self.current_vals.pop(k, None)
            else:
                self.current_vals[k] = orig
                restored_emit[k] = orig
        if restored_emit:
            self.values_signal.emit(restored_emit)

    def _commit_pending_adjustment(self, param):
        if getattr(self, "osd", None):
            self.osd.end_countdown()
        pending = self._adjust_hotkey_pending.pop(param, None)
        if not pending:
            return
        originals = pending.get("originals") or {}
        if not getattr(self, "adb_connected", False):
            self._revert_staged_adjustment(originals)
            return
        for k, orig in originals.items():
            self._control_rollback_values[k] = orig
        try:
            self._set_adjustable_display_value(param, pending["cfg"], pending["value"])
        except Exception as e:
            for k in originals:
                self._control_rollback_values.pop(k, None)
            self._revert_staged_adjustment(originals)
            self.log(f"可调快捷键提交失败: {e}")

    def _get_adjustable_display_value(self, cfg):
        setting = cfg["setting"]
        if setting in getattr(self, "current_vals", {}):
            val = self.current_vals.get(setting)
        else:
            if cfg.get("slider") in self.sliders:
                val = self.sliders[cfg["slider"]][0].value()
            else:
                val = cfg.get("default", cfg["min"])

        try:
            val = int(val)
        except Exception:
            val = cfg.get("default", cfg["min"])
        if cfg.get("ui_offset"):
            val += int(cfg["ui_offset"])
        return max(cfg["min"], min(cfg["max"], val))

    def _set_adjustable_display_value(self, param, cfg, value):
        setting = cfg["setting"]

        if cfg.get("screen_light"):
            self._set_screen_light_illumination(value)
            return

        if cfg.get("color_gain"):
            self._set_color_gain(cfg["label"], setting, cfg.get("jni"), value)
            return

        if cfg.get("media_volume"):
            self.set_media_volume(value)
            return

        settings_keys = cfg.get("settings", [setting])
        originals = {k: self._take_control_previous(k) for k in settings_keys}
        if not self.check_connection():
            self._revert_staged_adjustment(originals)
            return

        for k in settings_keys:
            self.current_vals[k] = value
        self.values_signal.emit({setting: value})
        self._mark_adb_busy(2.5)

        def do():
            with self.adb.transaction():
                if cfg.get("jni"):
                    self.adb.jni_set(cfg["jni"], value, check=True)
                    self.adb.refresh_pq(check=True)
                for k in settings_keys:
                    self.adb.put(k, str(value), check=True)

        def success():
            self.log(f"{cfg['label']}: {value}")
            self._note_picture_change()

        def failure():
            self._revert_staged_adjustment(originals)

        self._run_adb_action(
            cfg["label"],
            do,
            success,
            failure,
        )

    def query_setting_or_jni(self, sk, check=False):
        def as_int(value, fallback=0):
            try:
                return int(value)
            except Exception:
                if check:
                    raise RuntimeError(f"{sk} 返回了无效值：{value}") from None
                return fallback

        if sk in ("picture_local_dimming", "tv_picture_video_local_dimming"):
            v = self.adb.jni_get("g_video__vid_local_dimming", check=check)
            return as_int(v)
        elif sk in ("tv_picture_advanced_video_color_space", "tv_picture_video_color_space"):
            v = self.adb.jni_get("g_video__vid_gamut_mapping_mode", check=check)
            return as_int(v)
        elif sk == "picture_response_time":
            v = self.adb.jni_get("g_video__vid_od_response_time", check=check)
            return as_int(v)
        elif sk == MEMC_SETTINGS_KEY:
            mode = self.current_vals.get("picture_mode")
            if mode in (None, "", "null", "N/A"):
                mode = self.adb.get("picture_mode", check=check)
            v = self.adb.jni_get(memc_jni_key_for_mode(mode), check=check)
            return as_int(v)
        elif sk == "freesync":
            src = self.adb.get("mitv.tvplayer.hdmi.last.source", check=check)
            src_id = as_int(src)
            if src_id in (29, 30):
                fs = self.adb.jni_get("g_video__dp_adaptive_sync", check=check)
                return 1 if as_int(fs) == 1 else 0
            else:
                edid_raw, fs_raw = read_hdmi_edid_and_freesync(self.adb, check=check)
                return parse_hdmi_edid_flags(edid_raw, fs_raw)[1]
        elif sk == "volume_music_speaker":
            v = self.adb.media_volume(check=check)
            return as_int(v)
        else:
            # Standard settings key
            v = self.adb.get(sk, check=check)
            return as_int(v, fallback=v)

    def _hdr_memory_enabled(self):
        return bool(load_settings().get("hdr_sdr_local_dimming_enabled", False))

    def _hdr_picture_mode_follow_enabled(self):
        return bool(load_settings().get("hdr_picture_mode_follow_enabled", False))

    def _toggle_hdr_picture_mode_follow(self, state):
        enabled = self._is_checked_state(state)
        update_settings({"hdr_picture_mode_follow_enabled": enabled})
        if enabled:
            self._record_stable_primary_picture_mode()
        else:
            cancel_follow = getattr(self, "_cancel_pending_hdr_mode_follow", None)
            if callable(cancel_follow):
                cancel_follow()
        self.log(f"HDR 切换时跟随当前模式组: {'开启' if enabled else '关闭'}")

    def _close_behavior_is_direct_exit(self):
        return load_settings().get("close_behavior", "tray") == "exit"

    def _ld_memory_on_device(self):
        return bool(load_settings().get("hdr_local_dimming_memory_on_device", False))

    @staticmethod
    def _parse_ld_memory_state(text):
        result = {}
        for line in str(text or "").splitlines():
            if "=" not in line:
                continue
            key, value = line.split("=", 1)
            key = key.strip()
            if key in ("enabled", "suspended"):
                result[key] = value.strip() in ("1", "true")
            elif key in ("sdr", "hdr"):
                try:
                    result[key] = max(0, min(3, int(value.strip())))
                except (TypeError, ValueError):
                    pass
        return result

    def _ld_pc_bucket_values(self):
        memory = self._get_local_dimming_memory()
        return {k: memory[k] for k in ("sdr", "hdr") if isinstance(memory.get(k), int)}

    def _push_ld_state_to_device(self, *, enabled=None, suspended=None, ensure_daemon=False, bucket_values=None):
        """把设备端托管的开关/暂停标志与两桶值写到显示器（properties 文件 + 设置镜像）。

        只有一套 HDR/SDR 记忆：托管开启时把电脑端当前两桶值同步给
        设备（bucket_values 显式传入时覆盖设备文件里的对应桶），其余
        推送（暂停标志等）原样保留设备文件里的值。jar 学到的新值由
        _refresh_ld_device_memory 回读后写回电脑端记忆，完成双向同步。

        jar daemon 写不了 Settings.Global，所以权威状态是 properties
        文件；enabled/suspended 额外镜像一份到设置里，方便外部脚本读。
        """
        state = {
            "enabled": 1 if (self._hdr_memory_enabled() if enabled is None else enabled) else 0,
            "suspended": 1 if (self.memories_suspended_by_preset() if suspended is None else suspended) else 0,
        }
        written = {}

        def operation():
            if ensure_daemon and hasattr(self.adb, "ensure_daemon"):
                self.adb.ensure_daemon()
            try:
                existing = self._parse_ld_memory_state(
                    self.adb.shell(f"cat {LD_MEMORY_STATE_FILE}", check=False) or "")
            except Exception:
                existing = {}
            merged = dict(state)
            for key in ("sdr", "hdr"):
                if isinstance(existing.get(key), int):
                    merged[key] = existing[key]
            for key, val in (bucket_values or {}).items():
                if key in ("sdr", "hdr") and isinstance(val, int):
                    merged[key] = max(0, min(3, val))
            written.update(merged)
            content = "".join(f"{k}={v}\n" for k, v in merged.items())
            state_dir = LD_MEMORY_STATE_FILE.rsplit("/", 1)[0]
            tmp_file = LD_MEMORY_STATE_FILE + ".tmp"
            self.adb.shell(
                f"mkdir -p {state_dir} && printf '%s' '{content}' > {tmp_file} "
                f"&& mv {tmp_file} {LD_MEMORY_STATE_FILE}",
                check=True,
            )
            self.adb.put(LD_MEMORY_ENABLED_SETTING, str(merged["enabled"]), check=True)
            self.adb.put(LD_MEMORY_SUSPENDED_SETTING, str(merged["suspended"]), check=True)
            self._ld_device_memory = self._parse_ld_memory_state(content)

        def success():
            self._ld_device_suspended_pushed = bool(written.get("suspended", state["suspended"]))
            self.log(
                "设备端精密控光记忆: "
                f"{'开启' if written.get('enabled', state['enabled']) else '关闭'}"
                f"（SDR={LOCAL_DIMMING_NAMES.get(written.get('sdr'), '--')}，"
                f"HDR={LOCAL_DIMMING_NAMES.get(written.get('hdr'), '--')}）"
            )
            self._update_hdr_memory_status_label()

        self._run_adb_action("设备端精密控光记忆", operation, success)

    def _refresh_ld_device_memory(self, force=False):
        """限流地从设备读回两桶记忆值（jar 在 OSD 学习后会更新文件）。"""
        now = time.monotonic()
        if getattr(self, "_ld_device_reading", False):
            return
        if not force and now - getattr(self, "_ld_device_read_at", 0.0) < 10.0:
            return
        if not getattr(self, "adb_connected", False):
            return
        self._ld_device_reading = True
        self._ld_device_read_at = now

        def operation():
            out = self.adb.shell(f"cat {LD_MEMORY_STATE_FILE}", check=True) or ""
            parsed = self._parse_ld_memory_state(out)
            if parsed:
                self._ld_device_memory = parsed

        def success():
            self._ld_device_reading = False
            # 双向同步的回程：jar 学到的新档位写回电脑端那套记忆，
            # 之后无论哪端执行，用的都是同一套 HDR/SDR 值。
            if self._ld_memory_on_device():
                device_memory = getattr(self, "_ld_device_memory", {}) or {}
                current = self._get_local_dimming_memory()
                changed = {
                    key: device_memory[key]
                    for key in ("sdr", "hdr")
                    if isinstance(device_memory.get(key), int)
                    and device_memory.get(key) != current.get(key)
                }
                if changed:
                    update_settings({"local_dimming_memory": {**current, **changed}})
            self._update_hdr_memory_status_label()

        def failure():
            self._ld_device_reading = False

        self._run_adb_action("读取设备端精密控光记忆", operation, success, failure)

    def _sync_ld_device_suspended(self):
        if not self._ld_memory_on_device() or not self._hdr_memory_enabled():
            return
        if not getattr(self, "adb_connected", False):
            return
        desired = self.memories_suspended_by_preset()
        if getattr(self, "_ld_device_suspended_pushed", None) == desired:
            return
        self._ld_device_suspended_pushed = desired
        self._push_ld_state_to_device(suspended=desired)

    def _show_ld_auto_panel(self):
        dialog = getattr(self, "ld_auto_dialog", None)
        if dialog is None:
            return
        self._refresh_ld_device_memory(force=True)
        self._update_ld_jar_status_label()
        dialog.show_centered()

    def _update_ld_jar_status_label(self):
        """刷新自动控光弹窗里的 jar 状态一行（短文案）。

        两桶值已经在上面的记忆模式状态行里显示，jar 这边只报
        运行/托管状态和它当前看到的信号，不再重复配置数值。
        """
        status_label = getattr(self, "ld_jar_status_label", None)
        if status_label is None:
            return
        adb = getattr(self, "adb", None)
        if not getattr(self, "adb_connected", False) or adb is None:
            status_text = "jar 状态：未连接显示器"
        elif getattr(adb, "_daemon_ready", False):
            ld_enabled = getattr(adb, "_daemon_ld_enabled", None)
            bucket = getattr(adb, "_daemon_ld_bucket", None)
            if ld_enabled:
                bucket_text = {"hdr": "HDR", "sdr": "SDR"}.get(bucket)
                status_text = "jar 状态：运行中（托管中"
                status_text += f"，当前信号 {bucket_text}" if bucket_text else ""
                status_text += "）"
            elif ld_enabled is False:
                status_text = "jar 状态：运行中（未托管）"
            else:
                status_text = "jar 状态：运行中"
        elif getattr(adb, "is_daemon_mode", None) is not None and not adb.is_daemon_mode():
            status_text = "jar 状态：标准 ADB 模式下不可用"
        else:
            status_text = "jar 状态：未运行（连接后自动拉起）"
        status_label.setText(status_text)

    def _toggle_hdr_ld_on_device(self, state):
        on_device = self._is_checked_state(state)
        update_settings({"hdr_local_dimming_memory_on_device": on_device})
        self._ld_device_suspended_pushed = None
        if not self._hdr_memory_enabled():
            self.log(
                "设备端精密控光记忆: 已记住选择，开启分区控光记忆后生效"
                if on_device else "设备端精密控光记忆: 已切回电脑端"
            )
            self._update_hdr_memory_status_label()
            return
        if on_device:
            # 托管开启：把电脑端当前两套值直接同步给设备，之后双向同步。
            self.log("HDR/SDR 分区控光记忆: 改由显示器端运行（软件关闭后仍生效）")
            self._push_ld_state_to_device(
                ensure_daemon=True, bucket_values=self._ld_pc_bucket_values())
        else:
            self.log("HDR/SDR 分区控光记忆: 改由电脑端运行")
            # 先关掉设备端执行权，避免 jar 与 PC 轮询双写。
            self._push_ld_state_to_device(enabled=False)
        self._update_hdr_memory_status_label()

    def _toggle_hdr_local_dimming_memory(self, state):
        enabled = self._is_checked_state(state)
        update_settings({"hdr_sdr_local_dimming_enabled": enabled})
        if enabled:
            self._ensure_local_dimming_memory_defaults()
            self._hdr_last_state = None
            self._hdr_state_source = None
            self._hdr_windows_state = None
            self.log("HDR/SDR 分区控光记忆: 开启")
            if self._ld_memory_on_device():
                self._push_ld_state_to_device(
                    ensure_daemon=True, bucket_values=self._ld_pc_bucket_values())
                self._update_hdr_memory_status_label("正在同步到显示器端")
                return
            self._update_hdr_memory_status_label("正在检测 Windows HDR")
            self._schedule_hdr_memory_check("enabled", delay_ms=80)
        else:
            if self._ld_memory_on_device():
                self._push_ld_state_to_device(enabled=False)
            self.log("HDR/SDR 分区控光记忆: 关闭")
            self._update_hdr_memory_status_label()

    def _freesync_mode_memory_enabled(self):
        return bool(load_settings().get("freesync_mode_memory_enabled", False))

    def _picture_mode_display_name(self, mode):
        try:
            mode_int = int(mode)
        except (TypeError, ValueError):
            return str(mode)
        scene_name = PICTURE_SCENE_NAMES.get(mode_int) or self._picture_mode_group_name(mode_int)
        if scene_name:
            return f"{scene_name}（{mode_int}）"
        return f"未知场景（{mode_int}）"

    def _get_freesync_memory_mode(self):
        try:
            return int(load_settings().get("freesync_previous_mode"))
        except (TypeError, ValueError):
            return None

    def _remember_freesync_previous_mode(self):
        """记录 FreeSync 开启前的画面模式（开启后显示器会自动切到游戏模式）"""
        try:
            mode = int(self.current_vals.get("picture_mode"))
        except (TypeError, ValueError):
            return
        update_settings({"freesync_previous_mode": mode})
        self._update_freesync_memory_status_label()
        self.log(f"FreeSync 模式记忆: 记录开启前模式 {self._picture_mode_display_name(mode)}")

    def _toggle_freesync_mode_memory(self, state):
        enabled = self._is_checked_state(state)
        update_settings({"freesync_mode_memory_enabled": enabled})
        self.log(f"FreeSync Pro 模式记忆: {'开启' if enabled else '关闭'}")
        self._update_freesync_memory_status_label()

    def _update_freesync_memory_status_label(self):
        label = getattr(self, "freesync_memory_status_label", None)
        if not label:
            return
        enabled = self._freesync_mode_memory_enabled()
        mode = self._get_freesync_memory_mode()
        is_freesync_on = getattr(self, "current_vals", {}).get("freesync") == 1
        
        if is_freesync_on:
            mode_text = self._picture_mode_display_name(mode) if mode is not None else "--"
            prefix = "已开启" if enabled else "已关闭"
            label.setText(f"FreeSync 模式记忆：{prefix}，已记录开启前模式：{mode_text}（关闭后切回）")
        else:
            current_mode = getattr(self, "current_vals", {}).get("picture_mode")
            mode_text = self._picture_mode_display_name(current_mode) if current_mode is not None else "--"
            prefix = "已开启" if enabled else "已关闭"
            label.setText(f"FreeSync 模式记忆：{prefix}，开启时将记录当前模式：{mode_text}")

    # ── 准星模式联动 ──────────────────────────────────────────────
    # 准星 front_sight_index 是设备级 settings，与 picture_mode 解耦，
    # 不主动清理的话切到标准/电影等模式后准星依然显示。

    def _crosshair_game_mode_only_enabled(self):
        return bool(load_settings().get("crosshair_game_mode_only", True))

    def _get_crosshair_memory(self):
        try:
            return int(load_settings().get("crosshair_memory"))
        except (TypeError, ValueError):
            return None

    def _save_crosshair_memory(self, value):
        try:
            value = int(value)
        except (TypeError, ValueError):
            return
        update_settings({"crosshair_memory": value})
        self._update_crosshair_mode_status_label()

    def _clear_crosshair_memory(self):
        update_settings({"crosshair_memory": None})
        self._update_crosshair_mode_status_label()

    def _update_crosshair_mode_status_label(self):
        label = getattr(self, "crosshair_mode_status_label", None)
        if not label:
            return
        if not self._crosshair_game_mode_only_enabled():
            label.setText("准星模式联动：已关闭，准星在所有模式下都生效")
            return
        memory = self._get_crosshair_memory()
        memory_text = f"已记忆准星 {memory}" if memory else "暂无记忆"
        label.setText(f"准星模式联动：已开启（{memory_text}，离开游戏模式时自动隐藏）")

    def _toggle_crosshair_game_mode_only(self, state):
        enabled = self._is_checked_state(state)
        update_settings({"crosshair_game_mode_only": enabled})
        self.log(f"准星仅在游戏模式下生效: {'开启' if enabled else '关闭'}")
        self._update_crosshair_mode_status_label()
        if enabled:
            # 开启时立刻纠正一次当前状态（可能在非游戏模式下正显示着准星）
            self._reconcile_crosshair_mode_state()

    def _toggle_show_volume_osd(self, state):
        enabled = self._is_checked_state(state)
        update_settings({"show_volume_osd": enabled})
        self.log(f"调节显示器音量时显示音量条: {'开启' if enabled else '关闭'}")

    def _crosshair_value_from_vals(self):
        raw = getattr(self, "current_vals", {}).get("front_sight_index")
        if raw in (None, "", "null", "N/A"):
            return None
        try:
            return int(raw)
        except (TypeError, ValueError):
            return None

    def _reconcile_crosshair_mode_state(self):
        """按当前画面模式纠正准星：离开游戏模式记住并隐藏，进入游戏模式还原。

        由页面数据刷新驱动（含模式切换后的自动刷新），没有周期轮询——
        用显示器遥控器改模式时，会在下次刷新数据时纠正。

        隐藏是「只要在非游戏模式看到准星就清掉」；还原只在「模式跃迁进入
        游戏模式」时做一次，避免用户用显示器 OSD 主动关掉准星后又被打开。
        """
        if self.memories_suspended_by_preset():
            return
        if not self._crosshair_game_mode_only_enabled():
            return
        if not getattr(self, "adb_connected", False):
            return
        if getattr(self, "_crosshair_reconcile_busy", False):
            return
        current_vals = getattr(self, "current_vals", {})
        mode = current_vals.get("picture_mode")
        if mode in (None, "", "null", "N/A"):
            return
        crosshair = self._crosshair_value_from_vals()
        if crosshair is None:
            return

        previous_mode = getattr(self, "_crosshair_last_mode", None)
        self._crosshair_last_mode = mode
        in_game_mode = is_game_picture_mode(mode)

        if in_game_mode:
            entering_game_mode = (
                previous_mode is not None
                and not is_game_picture_mode(previous_mode)
            )
            memory = self._get_crosshair_memory()
            if entering_game_mode and crosshair == 0 and memory:
                self._apply_crosshair_mode_value(
                    memory, f"进入游戏模式，已恢复记忆的准星 {memory}"
                )
            return

        if crosshair != 0:
            self._save_crosshair_memory(crosshair)
            self._apply_crosshair_mode_value(
                0, f"离开游戏模式，已隐藏准星（记忆 {crosshair}）"
            )

    def _apply_crosshair_mode_value(self, value, message):
        self._crosshair_reconcile_busy = True
        self._mark_adb_busy(2.5)

        def operation():
            with self.adb.transaction():
                self.adb.put("front_sight_index", str(value), check=True)
                self.adb.refresh_game_ui(check=True)

        def success():
            self.log(message)
            self.current_vals["front_sight_index"] = value
            self._update_crosshair_mode_status_label()
            # 同步按钮高亮；重入的 reconcile 由 busy 标记挡住
            self.values_signal.emit({"front_sight_index": value})
            self._crosshair_reconcile_busy = False

        def failure():
            self._crosshair_reconcile_busy = False

        self._run_adb_action("准星模式联动", operation, success, failure)

    def _mark_adb_busy(self, seconds=2.0):
        self._adb_busy_until = max(getattr(self, "_adb_busy_until", 0.0), time.monotonic() + seconds)

    def _adb_channel_busy(self):
        if getattr(self, "_pl_mode_transition_active", False):
            return True
        if time.monotonic() < getattr(self, "_adb_busy_until", 0.0):
            return True
        if getattr(self, "_page_loading", None):
            return True
        for timer in getattr(self, "_adjust_hotkey_timers", {}).values():
            if timer.isActive():
                return True
        for timer in getattr(self, "_cycle_hotkey_timers", {}).values():
            if timer.isActive():
                return True
        return False

    def _schedule_hdr_memory_check(self, reason="manual", delay_ms=500):
        QTimer.singleShot(delay_ms, lambda r=reason: self._poll_hdr_memory_state(r))

    def _apply_hdr_target_resolution(self):
        """按当前设置 + 最近一次枚举结果，算出"要读哪块屏、标签上显示什么"。

        枚举只发生在建页面和展开下拉时（`pages._reload_hdr_target_displays`）；
        这里只做解析，不碰 Win32 —— HDR 状态每 3 秒轮询一次，不能每次都去枚举。
        """
        displays = getattr(self, "_hdr_target_displays", None) or []
        configured = load_settings().get("hdr_target_display_id", "") or ""
        target = resolve_hdr_target_display(displays, configured)
        self._hdr_target_display_label = target["label"] if target else None
        self._hdr_target_device_name = target["device_name"] if target else None

    def _query_windows_hdr_state(self):
        """查已解析好的那块屏的 HDR 状态；没有目标屏就直接返回 None。"""
        device_name = getattr(self, "_hdr_target_device_name", None)
        if not device_name:
            return None
        try:
            return query_windows_hdr_enabled(target_device_name=device_name)
        except Exception:
            return None

    def _query_windows_display_mode(self):
        """读取已解析目标屏的当前分辨率与刷新率签名；无目标屏时返回 None。"""
        device_name = getattr(self, "_hdr_target_device_name", None)
        if not device_name:
            return None
        try:
            return query_windows_display_mode(device_name)
        except Exception:
            return None

    def _suppress_display_change_refresh(self, seconds=3.0):
        self._display_change_refresh_suppress_until = max(
            getattr(self, "_display_change_refresh_suppress_until", 0.0),
            time.monotonic() + seconds,
        )

    def _select_hdr_target_display(self, index):
        ids = getattr(self, "_hdr_target_display_ids", [])
        if not 0 <= index < len(ids):
            return
        update_settings({"hdr_target_display_id": ids[index]})
        # 换目标屏：重算缓存并立刻刷新状态标签（不用等下一次轮询）
        self._apply_hdr_target_resolution()
        self._update_hdr_memory_status_label("切换目标显示器")
        self._hdr_last_state = None
        self._display_last_mode = None
        self._schedule_hdr_memory_check("切换目标显示器", delay_ms=80)

    def _poll_hdr_memory_state(self, reason="timer"):
        visible_interval = 3000
        background_interval = 8000
        target_interval = visible_interval if self.isVisible() and not self.isMinimized() else background_interval
        if hasattr(self, "hdr_memory_timer") and self.hdr_memory_timer.interval() != target_interval:
            self.hdr_memory_timer.setInterval(target_interval)

        if not getattr(self, "adb_connected", False):
            # 未连接时不写 _hdr_last_state / _display_last_mode，确保连上后能可靠应用记忆
            self._hdr_last_state = None
            self._hdr_state_source = None
            self._display_last_mode = None
            cancel_follow = getattr(self, "_cancel_pending_hdr_mode_follow", None)
            if callable(cancel_follow):
                cancel_follow()
            cancel_slot = getattr(self, "_cancel_pending_hdr_preset_slot", None)
            if callable(cancel_slot):
                cancel_slot()
            self._hdr_windows_state = self._query_windows_hdr_state()
            if self._hdr_windows_state is None:
                self._update_hdr_memory_status_label("Windows HDR 状态未知")
            else:
                self._update_hdr_memory_status_label("等待连接显示器")
            return

        if is_screen_off_online(getattr(self, "current_vals", {})):
            self._update_hdr_memory_status_label("显示器息屏中（暂停联动）")
            return

        if self._ld_memory_on_device():
            self._refresh_ld_device_memory()
            self._sync_ld_device_suspended()

        win_state = self._query_windows_hdr_state()
        if win_state is None:
            self._hdr_windows_state = None
            self._hdr_last_state = None
            self._hdr_state_source = None
            cancel_follow = getattr(self, "_cancel_pending_hdr_mode_follow", None)
            if callable(cancel_follow):
                cancel_follow()
            cancel_slot = getattr(self, "_cancel_pending_hdr_preset_slot", None)
            if callable(cancel_slot):
                cancel_slot()
            self._update_hdr_memory_status_label("Windows HDR 状态未知")
            update_banner = getattr(self, "_update_preset_banner", None)
            if callable(update_banner):
                update_banner()
        else:
            self._on_hdr_memory_state_detected(win_state, "Windows HDR")

        mode = self._query_windows_display_mode()
        if mode is None:
            self._display_last_mode = None
        else:
            self._reconcile_display_mode_state(mode)

    def _reconcile_display_mode_state(self, mode):
        previous = getattr(self, "_display_last_mode", None)
        self._display_last_mode = mode
        if previous is None or mode == previous:
            return
        timer = getattr(self, "_display_change_refresh_timer", None)
        if timer is not None and timer.isActive():
            return
        self._schedule_display_change_refresh("显示模式变化", delay_ms=200)

    def _on_hdr_memory_state_detected(self, state, source):
        if state is None:
            self._update_hdr_memory_status_label("信号状态未知")
            return
        self._hdr_windows_state = state
        self._reconcile_hdr_memory_state(source)

    def _record_stable_primary_picture_mode(self, mode=None, *, hdr_state=None):
        """在 HDR 状态稳定时记录当前归属的主模式组（14/10/9），防止固件抢先切模式冲掉切前状态。"""
        if mode is None:
            current_vals = getattr(self, "current_vals", {})
            mode = current_vals.get("picture_mode")
            if mode in (None, "", "null", "N/A", 0, "0"):
                mode = DisplayFeaturesMixin._active_picture_scene_mode(self)
        if mode is None or isinstance(mode, (bool, float)):
            return
        try:
            mode_int = int(str(mode).strip()) if isinstance(mode, str) else int(mode)
        except (TypeError, ValueError):
            return
        if mode_int == 0:
            return
        state = getattr(self, "_hdr_last_state", None) if hdr_state is None else hdr_state
        if isinstance(state, bool) and is_hdr_tone_mapping_picture_mode(mode_int) != state:
            # 面板已先于 Windows HDR 轮询跳到另一信号池的场景，不覆盖切前主模式记忆
            return
        self._hdr_last_known_primary_mode = primary_picture_mode(mode_int)

    def _resolve_pre_switch_primary_mode(self, previous_hdr_state):
        """在 Windows HDR 状态切换瞬间，尽量还原切换前所在的主模式组（14/10/9）。"""
        current_vals = getattr(self, "current_vals", {})
        raw_mode = current_vals.get("picture_mode")
        if raw_mode in (None, "", "null", "N/A", 0, "0"):
            raw_mode = DisplayFeaturesMixin._active_picture_scene_mode(self)
        mode_int = None
        if raw_mode is not None and not isinstance(raw_mode, (bool, float)):
            try:
                mode_int = int(str(raw_mode).strip()) if isinstance(raw_mode, str) else int(raw_mode)
            except (TypeError, ValueError):
                mode_int = None
        if mode_int is not None and mode_int != 0:
            if not isinstance(previous_hdr_state, bool) or (
                is_hdr_tone_mapping_picture_mode(mode_int) == previous_hdr_state
            ):
                return primary_picture_mode(mode_int)
        return getattr(self, "_hdr_last_known_primary_mode", None)

    def _resolve_hdr_mode_follow_target(self, is_hdr, pre_switch_primary=None):
        """计算 Windows HDR/SDR 切换后应自动跟随的目标 picture_mode；无需切换返回 (None, None)。"""
        if self.memories_suspended_by_preset() or not self._hdr_picture_mode_follow_enabled():
            return None, None
        primary = (
            pre_switch_primary
            if pre_switch_primary is not None
            else getattr(self, "_hdr_last_known_primary_mode", None)
        )
        if primary is None:
            return None, None
        target = resolve_target_picture_mode(primary, is_hdr=bool(is_hdr))
        if target is None:
            return None, None
        return target, "HDR/SDR 模式组跟随"

    def _cancel_pending_hdr_mode_follow(self):
        self._hdr_mode_follow_pending = None
        follow_timer = getattr(self, "_hdr_mode_follow_timer", None)
        if follow_timer is not None and callable(getattr(follow_timer, "stop", None)):
            follow_timer.stop()

    def _schedule_hdr_picture_mode_follow(self, target, is_hdr, reason, delay_ms=650):
        self._hdr_mode_follow_pending = {
            "target": int(target),
            "is_hdr": bool(is_hdr),
            "reason": reason,
        }
        timer = getattr(self, "_hdr_mode_follow_timer", None)
        if timer is not None:
            timer.stop()
            timer.start(delay_ms)
        else:
            QTimer.singleShot(delay_ms, self._apply_hdr_picture_mode_follow)

    def _apply_hdr_picture_mode_follow(self):
        pending = getattr(self, "_hdr_mode_follow_pending", None)
        if not pending:
            return
        if self.memories_suspended_by_preset() or not self._hdr_picture_mode_follow_enabled():
            self._hdr_mode_follow_pending = None
            return
        if getattr(self, "_cleanup_done", False) or not getattr(self, "adb_connected", False):
            self._hdr_mode_follow_pending = None
            return
        if is_screen_off_online(getattr(self, "current_vals", {})):
            self._hdr_mode_follow_pending = None
            return
        current_hdr = getattr(self, "_hdr_last_state", None)
        if isinstance(current_hdr, bool) and current_hdr != pending["is_hdr"]:
            self._hdr_mode_follow_pending = None
            return
        if self._adb_channel_busy():
            self._schedule_hdr_picture_mode_follow(
                pending["target"],
                pending["is_hdr"],
                pending["reason"],
                delay_ms=400,
            )
            return

        self._hdr_mode_follow_pending = None
        target = int(pending["target"])
        is_hdr = bool(pending["is_hdr"])
        reason = pending["reason"]
        state_name = "HDR" if is_hdr else "SDR"
        target_label = self._picture_mode_display_name(target)
        follow_busy_deadline = time.monotonic() + 2.5
        self._mark_adb_busy(2.5)
        self._local_dimming_memory_suppress_until = max(
            getattr(self, "_local_dimming_memory_suppress_until", 0.0),
            time.monotonic() + 3.0,
        )
        outcome = {"written": False}

        def _release_follow_busy():
            if getattr(self, "_adb_busy_until", 0.0) <= follow_busy_deadline + 0.05:
                self._adb_busy_until = 0.0

        def _should_reapply_ld():
            return (
                self._hdr_memory_enabled()
                and not self._ld_memory_on_device()
                and not self.memories_suspended_by_preset()
            )

        def operation():
            with self.adb.transaction():
                live_int = None
                if hasattr(self.adb, "get"):
                    try:
                        live_raw = self.adb.get("picture_mode", check=False)
                        if live_raw not in (None, "", "null", "N/A"):
                            live_int = int(str(live_raw).strip())
                    except Exception:
                        live_int = None
                if live_int == target:
                    outcome["written"] = False
                    return
                self.adb.put("picture_mode", str(target), check=True)
                self.adb.refresh_pq(check=True)
                outcome["written"] = True

        def success():
            _release_follow_busy()
            self.current_vals["picture_mode"] = target
            self.current_vals.pop("picture_preset_scenario", None)
            self._record_stable_primary_picture_mode(target, hdr_state=is_hdr)
            highlight_mode = getattr(self, "_highlight_mode", None)
            if callable(highlight_mode):
                highlight_mode(target)
            if outcome["written"]:
                self._local_dimming_memory_suppress_until = max(
                    getattr(self, "_local_dimming_memory_suppress_until", 0.0),
                    time.monotonic() + 3.0,
                )
                self.log(f"{reason}（{state_name}）: 自动切换至 {target_label}")
                if getattr(self, "osd", None):
                    self.osd.show_hud(
                        f"{state_name} 画面模式",
                        PICTURE_SCENE_NAMES.get(target, str(target)),
                    )
                if _should_reapply_ld():
                    self._hdr_memory_force_apply = True
                    self._schedule_hdr_memory_apply(delay_ms=500)
                page_loaded = getattr(self, "_page_loaded", None)
                if isinstance(page_loaded, set):
                    page_loaded.discard("picturePage")
                    page_loaded.discard("gamePage")
                refresh_timer = getattr(self, "_hdr_picture_refresh_timer", None)
                if refresh_timer is not None:
                    refresh_timer.stop()
                    refresh_timer.start(1500)
            else:
                emit_detail_log(self, f"{reason}（{state_name}）: 设备已处于 {target_label}，无需切换")
                if _should_reapply_ld():
                    self._schedule_hdr_memory_apply(delay_ms=120)

        def failure():
            _release_follow_busy()
            if _should_reapply_ld():
                self._schedule_hdr_memory_apply(delay_ms=200)

        self._run_adb_action(f"{state_name} 画面模式跟随", operation, success, failure)

    def _resolve_hdr_preset_slot_transition(self, is_hdr):
        """计算激活预设在 Windows SDR<->HDR 切换时应自动应用的画面槽位。

        返回 `(preset_id, preset_name, pic_values, mode_only)`；无需切换返回 None。
        """
        active_id = self.active_preset_id()
        if not active_id:
            return None
        preset = find_preset(load_settings().get("presets") or [], active_id)
        if preset is None:
            return None
        opts = normalize_preset_options(preset.get("options"))
        if not opts.get("picture", True):
            return None
        preset_name = preset.get("name") or active_id
        state = bool(is_hdr)
        sdr_pic, _ = split_preset_values(
            filter_values_by_preset_options(preset.get("values") or {}, opts)
        )
        hdr_pic = filter_hdr_picture_values(preset.get("hdr_values") or {}, opts)
        legacy_hdr_in_values = (
            bool(sdr_pic)
            and not hdr_pic
            and is_hdr_tone_mapping_picture_mode(sdr_pic.get("picture_mode"))
        )
        if state:
            if hdr_pic:
                return active_id, preset_name, hdr_pic, False
            if legacy_hdr_in_values:
                return active_id, preset_name, sdr_pic, False
            if "picture_mode" in sdr_pic:
                target = resolve_preset_picture_mode(sdr_pic, is_hdr=True)
                if target is not None:
                    return active_id, preset_name, {"picture_mode": target}, True
            return None

        if sdr_pic and not legacy_hdr_in_values:
            return active_id, preset_name, sdr_pic, False
        fallback_pic = hdr_pic or sdr_pic
        if "picture_mode" in fallback_pic:
            target = resolve_preset_picture_mode(fallback_pic, is_hdr=False)
            if target is not None:
                return active_id, preset_name, {"picture_mode": target}, True
        return None

    def _cancel_pending_hdr_preset_slot(self):
        self._hdr_preset_slot_pending = None
        self._hdr_preset_slot_seq = getattr(self, "_hdr_preset_slot_seq", 0) + 1
        slot_timer = getattr(self, "_hdr_preset_slot_timer", None)
        if slot_timer is not None and callable(getattr(slot_timer, "stop", None)):
            slot_timer.stop()

    def _schedule_hdr_preset_slot_apply(
        self, preset_id, pic_values, *, is_hdr, preset_name, mode_only=False, delay_ms=650
    ):
        seq = getattr(self, "_hdr_preset_slot_seq", 0) + 1
        self._hdr_preset_slot_seq = seq
        self._hdr_preset_slot_pending = {
            "seq": seq,
            "preset_id": preset_id,
            "values": dict(pic_values or {}),
            "is_hdr": bool(is_hdr),
            "preset_name": preset_name,
            "mode_only": bool(mode_only),
        }
        timer = getattr(self, "_hdr_preset_slot_timer", None)
        if timer is not None:
            timer.stop()
            timer.start(delay_ms)
        else:
            QTimer.singleShot(
                delay_ms,
                lambda expected_seq=seq: self._apply_hdr_preset_slot(expected_seq),
            )

    def _apply_hdr_preset_slot(self, expected_seq=None):
        pending = getattr(self, "_hdr_preset_slot_pending", None)
        if not pending:
            return
        if expected_seq is not None and pending.get("seq") != expected_seq:
            return
        if getattr(self, "_cleanup_done", False) or not getattr(self, "adb_connected", False):
            self._hdr_preset_slot_pending = None
            return
        if is_screen_off_online(getattr(self, "current_vals", {})):
            self._hdr_preset_slot_pending = None
            return
        if self.active_preset_id() != pending["preset_id"]:
            self._hdr_preset_slot_pending = None
            return
        if getattr(self, "_hdr_last_state", None) != pending["is_hdr"]:
            self._hdr_preset_slot_pending = None
            return
        preset = find_preset(load_settings().get("presets") or [], pending["preset_id"])
        if preset is None or not normalize_preset_options(preset.get("options")).get("picture", True):
            self._hdr_preset_slot_pending = None
            return
        if self._adb_channel_busy():
            self._schedule_hdr_preset_slot_apply(
                pending["preset_id"],
                pending["values"],
                is_hdr=pending["is_hdr"],
                preset_name=pending["preset_name"],
                mode_only=pending.get("mode_only", False),
                delay_ms=400,
            )
            return

        self._hdr_preset_slot_pending = None
        pic_values = dict(pending["values"])
        is_hdr = bool(pending["is_hdr"])
        preset_name = pending["preset_name"]
        mode_only = bool(pending.get("mode_only", False))
        state_name = "HDR" if is_hdr else "SDR"

        sync_timer = getattr(self, "_preset_sync_timer", None)
        if sync_timer is not None and callable(getattr(sync_timer, "stop", None)):
            sync_timer.stop()

        if mode_only:
            target = int(pic_values["picture_mode"])
            target_label = self._picture_mode_display_name(target)
            slot_busy_deadline = time.monotonic() + 2.5
            self._mark_adb_busy(2.5)
            self._local_dimming_memory_suppress_until = max(
                getattr(self, "_local_dimming_memory_suppress_until", 0.0),
                time.monotonic() + 3.0,
            )
            outcome = {"written": False}

            def _release_slot_busy():
                if getattr(self, "_adb_busy_until", 0.0) <= slot_busy_deadline + 0.05:
                    self._adb_busy_until = 0.0

            def operation():
                with self.adb.transaction():
                    live_int = None
                    if hasattr(self.adb, "get"):
                        try:
                            live_raw = self.adb.get("picture_mode", check=False)
                            if live_raw not in (None, "", "null", "N/A"):
                                live_int = int(str(live_raw).strip())
                        except Exception:
                            live_int = None
                    if live_int == target:
                        outcome["written"] = False
                        return
                    self.adb.put("picture_mode", str(target), check=True)
                    self.adb.refresh_pq(check=True)
                    outcome["written"] = True

            def success():
                _release_slot_busy()
                self.current_vals["picture_mode"] = target
                self.current_vals.pop("picture_preset_scenario", None)
                self._record_stable_primary_picture_mode(target, hdr_state=is_hdr)
                highlight_mode = getattr(self, "_highlight_mode", None)
                if callable(highlight_mode):
                    highlight_mode(target)
                if outcome["written"]:
                    self._local_dimming_memory_suppress_until = max(
                        getattr(self, "_local_dimming_memory_suppress_until", 0.0),
                        time.monotonic() + 3.0,
                    )
                    self.log(f"预设「{preset_name}」{state_name} 场景: 自动切换至 {target_label}")
                    if getattr(self, "osd", None):
                        self.osd.show_hud(f"{state_name} 预设", preset_name)
                    page_loaded = getattr(self, "_page_loaded", None)
                    if isinstance(page_loaded, set):
                        page_loaded.discard("picturePage")
                        page_loaded.discard("gamePage")
                    refresh_timer = getattr(self, "_hdr_picture_refresh_timer", None)
                    if refresh_timer is not None:
                        refresh_timer.stop()
                        refresh_timer.start(1500)
                else:
                    emit_detail_log(
                        self,
                        f"预设「{preset_name}」{state_name} 场景: 设备已处于 {target_label}，无需切换",
                    )

            def failure(*_args):
                _release_slot_busy()

            self._run_adb_action(f"{state_name} 预设场景切换", operation, success, failure)
            return

        picture_only_opts = {
            group_id: (group_id == "picture")
            for group_id in default_preset_options()
        }
        seconds = self._preset_suppress_seconds()
        slot_busy_deadline = time.monotonic() + seconds
        self._mark_adb_busy(seconds)
        self._suppress_display_change_refresh(seconds)
        self._local_dimming_memory_suppress_until = max(
            getattr(self, "_local_dimming_memory_suppress_until", 0.0),
            slot_busy_deadline,
        )
        if getattr(self, "osd", None):
            self.osd.show_hud(f"{state_name} 预设", preset_name)
        outcome = {}

        def _release_slot_guards():
            if getattr(self, "_adb_busy_until", 0.0) <= slot_busy_deadline + 0.05:
                self._adb_busy_until = 0.0
            now = time.monotonic()
            self._local_dimming_memory_suppress_until = min(
                getattr(self, "_local_dimming_memory_suppress_until", 0.0),
                now + 2.5,
            )
            self._display_change_refresh_suppress_until = min(
                getattr(self, "_display_change_refresh_suppress_until", 0.0),
                now + 2.5,
            )

        def operation():
            with self.adb.transaction():
                outcome["result"] = apply_preset(
                    self.adb,
                    pic_values,
                    options=picture_only_opts,
                    is_hdr=is_hdr,
                )

        def success():
            _release_slot_guards()
            result = outcome.get("result")
            if result is None:
                return
            self.log(f"自动切换预设「{preset_name}」（{state_name} 画面）：{result.summary()}")
            for name, reason in result.skipped:
                emit_detail_log(self, f"  · 跳过 {name}（{reason}）")
            for name, error in result.failed:
                self.log(f"  · 失败 {name}：{error}")
            failed_keys = set()
            for name, _error in result.failed:
                failed_keys.update(_PRESET_LABEL_KEYS.get(name, ()))
            skipped_keys = set()
            for name, _reason in result.skipped:
                skipped_keys.update(_PRESET_LABEL_KEYS.get(name, ()))
            applied_values = {
                k: v for k, v in pic_values.items()
                if k not in failed_keys and k not in skipped_keys
            }
            if "picture_mode" in applied_values:
                routed_mode = resolve_preset_picture_mode(pic_values, is_hdr=is_hdr)
                if routed_mode is not None:
                    applied_values["picture_mode"] = routed_mode
            self.current_vals.update(applied_values)
            if "picture_mode" in applied_values:
                self.current_vals.pop("picture_preset_scenario", None)
                self._record_stable_primary_picture_mode(
                    applied_values["picture_mode"],
                    hdr_state=is_hdr,
                )
                highlight_mode = getattr(self, "_highlight_mode", None)
                if callable(highlight_mode):
                    highlight_mode(applied_values["picture_mode"])
            page_loaded = getattr(self, "_page_loaded", None)
            if isinstance(page_loaded, set):
                page_loaded.discard("picturePage")
                page_loaded.discard("gamePage")
            refresh_timer = getattr(self, "_hdr_picture_refresh_timer", None)
            if refresh_timer is not None:
                refresh_timer.stop()
                refresh_timer.start(1500)

        def failure(*_args):
            _release_slot_guards()

        self._run_adb_action(f"{state_name} 预设切换", operation, success, failure)

    def _reconcile_hdr_memory_state(self, source=None):
        cancel_follow = getattr(self, "_cancel_pending_hdr_mode_follow", None)
        cancel_slot = getattr(self, "_cancel_pending_hdr_preset_slot", None)
        update_banner = getattr(self, "_update_preset_banner", None)
        windows_state = getattr(self, "_hdr_windows_state", None)
        if windows_state is None:
            self._hdr_last_state = None
            self._hdr_state_source = None
            if callable(cancel_follow):
                cancel_follow()
            if callable(cancel_slot):
                cancel_slot()
            self._update_hdr_memory_status_label(source or "信号状态未知")
            if callable(update_banner):
                update_banner()
            return
        state = windows_state

        previous = getattr(self, "_hdr_last_state", None)
        # previous 为 None 表示连接/启动后的首次检测：只是确立基线，并非真正的 HDR 切换。
        # 首次检测是否会走到“已连接”分支取决于轮询与连接完成的时序，之前靠这个竞争来决定
        # 要不要刷新，很不稳定；这里显式区分基线与真实切换，让行为确定。
        is_baseline = previous is None
        changed = state != previous
        resolve_pre = getattr(self, "_resolve_pre_switch_primary_mode", None)
        pre_switch_primary = (
            resolve_pre(previous)
            if (changed and not is_baseline and callable(resolve_pre))
            else None
        )
        self._hdr_last_state = state
        self._hdr_state_source = "Windows"
        if not changed or is_baseline:
            record_primary = getattr(self, "_record_stable_primary_picture_mode", None)
            if callable(record_primary):
                record_primary(hdr_state=state)
        self._update_hdr_memory_status_label(source)
        update_tone_visibility = getattr(self, "_update_hdr_tone_mapping_visibility", None)
        if callable(update_tone_visibility):
            update_tone_visibility()
        if changed:
            if callable(update_banner):
                update_banner()
            memory_enabled = self._hdr_memory_enabled()
            mode_follow_scheduled = False
            preset_slot_scheduled = False
            if not is_baseline:
                resolve_slot = getattr(self, "_resolve_hdr_preset_slot_transition", None)
                schedule_slot = getattr(self, "_schedule_hdr_preset_slot_apply", None)
                slot_plan = (
                    resolve_slot(state)
                    if (callable(resolve_slot) and callable(schedule_slot))
                    else None
                )
                if slot_plan is not None:
                    preset_id, preset_name, pic_values, mode_only = slot_plan
                    preset_slot_scheduled = True
                    if callable(cancel_follow):
                        cancel_follow()
                    schedule_slot(
                        preset_id,
                        pic_values,
                        is_hdr=state,
                        preset_name=preset_name,
                        mode_only=mode_only,
                        delay_ms=650,
                    )
                else:
                    if callable(cancel_slot):
                        cancel_slot()
                    resolve_follow = getattr(self, "_resolve_hdr_mode_follow_target", None)
                    schedule_follow = getattr(self, "_schedule_hdr_picture_mode_follow", None)
                    if callable(resolve_follow) and callable(schedule_follow):
                        follow_target, follow_reason = resolve_follow(
                            state, pre_switch_primary=pre_switch_primary
                        )
                        if follow_target is not None:
                            mode_follow_scheduled = True
                            schedule_follow(follow_target, state, follow_reason, delay_ms=650)
                        elif callable(cancel_follow):
                            cancel_follow()
            if memory_enabled:
                ld_on_device_fn = getattr(self, "_ld_memory_on_device", None)
                suspended_fn = getattr(self, "memories_suspended_by_preset", None)
                ld_on_device = bool(ld_on_device_fn()) if callable(ld_on_device_fn) else False
                suspended = bool(suspended_fn()) if callable(suspended_fn) else False
                if mode_follow_scheduled and not ld_on_device and not suspended:
                    # 写 picture_mode 会让固件重载该场景默认精密控光；等模式跟随落地后
                    # 再统一补发控光记忆，避免先写入被紧接着的模式切换冲掉。
                    apply_timer = getattr(self, "_hdr_memory_apply_timer", None)
                    if apply_timer is not None and callable(getattr(apply_timer, "stop", None)):
                        apply_timer.stop()
                else:
                    self._schedule_hdr_memory_apply(delay_ms=120)
            # 首次基线检测不当作“切换”：连接时已加载/预加载画面页，无需重复刷新。
            # 仅在真实切换(SDR↔HDR)、或开启记忆需要回读已应用结果时才刷新。
            if not is_baseline or memory_enabled:
                refresh_delay = (
                    900
                    if (mode_follow_scheduled or preset_slot_scheduled)
                    else (300 if memory_enabled else 0)
                )
                self._schedule_picture_refresh_after_hdr_change(
                    state,
                    initial_delay_ms=refresh_delay,
                    is_switch=not is_baseline,
                )

    def _refresh_display_and_game_pages(self):
        """同时强制回读画面设置与游戏设置页，使 OSD/系统改动能同步到两边面板。"""
        targets = ("picturePage", "gamePage")
        if hasattr(self, "_refresh_pages"):
            self._refresh_pages(targets, force=True)
            return
        for page_name in targets:
            self._page_loaded.discard(page_name)
            self._refresh_page_data(page_name)

    def _retry_display_or_hdr_refresh_if_busy(self, callback, retries):
        apply_timer = getattr(self, "_hdr_memory_apply_timer", None)
        follow_timer = getattr(self, "_hdr_mode_follow_timer", None)
        slot_timer = getattr(self, "_hdr_preset_slot_timer", None)
        loading = getattr(self, "_page_loading", set())
        busy = (
            (apply_timer is not None and apply_timer.isActive())
            or (follow_timer is not None and follow_timer.isActive())
            or (slot_timer is not None and slot_timer.isActive())
            or self._adb_channel_busy()
            or ("picturePage" in loading or "gamePage" in loading)
        )
        if not busy:
            return False
        if retries > 0:
            QTimer.singleShot(400, lambda r=retries - 1: callback(r))
        return True

    def _schedule_display_change_refresh(self, reason="windows_event", delay_ms=900):
        if not getattr(self, "adb_connected", False):
            return
        if time.monotonic() < getattr(self, "_display_change_refresh_suppress_until", 0.0):
            return
        self._display_change_refresh_pending_reason = reason
        timer = getattr(self, "_display_change_refresh_timer", None)
        if timer is not None:
            timer.stop()
            timer.start(delay_ms)
        else:
            QTimer.singleShot(delay_ms, self._refresh_pages_after_display_change)

    def _refresh_pages_after_display_change(self, retries=8):
        if not getattr(self, "adb_connected", False):
            return
        if time.monotonic() < getattr(self, "_display_change_refresh_suppress_until", 0.0):
            return
        if self._retry_display_or_hdr_refresh_if_busy(
            self._refresh_pages_after_display_change, retries
        ):
            return
        reason = getattr(self, "_display_change_refresh_pending_reason", "Windows 显示变化")
        self.log(f"检测到 Windows 显示变化（{reason}），刷新画面和游戏页面数据...")
        self._refresh_display_and_game_pages()

    def _schedule_picture_refresh_after_hdr_change(self, state, initial_delay_ms=0, is_switch=True):
        if not getattr(self, "adb_connected", False):
            return
        display_timer = getattr(self, "_display_change_refresh_timer", None)
        if display_timer is not None and display_timer.isActive():
            display_timer.stop()
        state_name = "HDR" if state else "SDR"
        if is_switch:
            self.log(f"检测到 Windows HDR 切换为 {state_name}，刷新画面和游戏页面数据...")
        else:
            self.log(f"检测到当前 Windows 为 {state_name}，应用 HDR 记忆并刷新画面和游戏页面数据...")
        self._page_loaded.discard("picturePage")
        self._page_loaded.discard("gamePage")
        QTimer.singleShot(initial_delay_ms, lambda: self._refresh_picture_data_after_hdr_change())
        timer = getattr(self, "_hdr_picture_refresh_timer", None)
        if timer:
            timer.stop()
            timer.start(3500)

    def _refresh_picture_data_after_hdr_change(self, retries=8):
        if not getattr(self, "adb_connected", False):
            return
        self._page_loaded.discard("picturePage")
        self._page_loaded.discard("gamePage")
        if self._retry_display_or_hdr_refresh_if_busy(
            self._refresh_picture_data_after_hdr_change, retries
        ):
            return
        self._refresh_display_and_game_pages()

    def _update_hdr_memory_status_label(self, source=None):
        label = getattr(self, "hdr_memory_status_label", None)
        if not label:
            return
        enabled = self._hdr_memory_enabled()
        state = getattr(self, "_hdr_last_state", None)
        state_text = "未知" if state is None else ("HDR" if state else "SDR")
        state_source = getattr(self, "_hdr_state_source", None)
        state_source_text = f"（{state_source}）" if state_source and state is not None else ""
        # 本主机页的状态行只显示电脑端那一套值；设备端的值在其他信源页看。
        memory = self._get_local_dimming_memory()
        sdr_val = memory.get("sdr")
        hdr_val = memory.get("hdr")
        sdr_text = LOCAL_DIMMING_NAMES.get(sdr_val, "--") if isinstance(sdr_val, int) else "--"
        hdr_text = LOCAL_DIMMING_NAMES.get(hdr_val, "--") if isinstance(hdr_val, int) else "--"
        prefix = "已开启" if enabled else "已关闭"
        source_text = f"，{source}" if source and state is None else ""
        runtime_note = ""
        if enabled and self._close_behavior_is_direct_exit() and not self._ld_memory_on_device():
            runtime_note = "；已选择直接退出，此功能仅在应用运行时生效"
            label.setTextColor(QColor(216, 59, 1), QColor(216, 59, 1))
        else:
            label.setTextColor(QColor(120, 120, 120), QColor(255, 255, 255, 140))
        configured = load_settings().get("hdr_target_display_id") or ""
        target = getattr(self, "_hdr_target_display_label", None)
        if target:
            # 手动选过就标「手动指定」，否则是自动识别挑的 —— 让用户知道凭什么读这块屏
            target = f"{target}（{'手动指定' if configured else '自动识别'}）"
        elif configured:
            target = "已选定的显示器已断开"
        else:
            target = "未找到目标显示器"
        label.setText(
            f"目标屏：{target}；分区控光记忆：{prefix}"
            f"{'（显示器端）' if self._ld_memory_on_device() else ''}，当前信号：{state_text}"
            f"{state_source_text}，记忆模式：SDR={sdr_text}，HDR={hdr_text}"
            f"{source_text}{runtime_note}"
        )
        self._update_ld_jar_status_label()

    def _schedule_hdr_memory_apply(self, delay_ms=250):
        timer = getattr(self, "_hdr_memory_apply_timer", None)
        if not timer:
            return
        timer.stop()
        timer.start(delay_ms)

    def _apply_hdr_memory_for_current_state(self):
        if self.memories_suspended_by_preset():
            self._hdr_memory_force_apply = False
            return
        if self._ld_memory_on_device():
            # 显示器端 jar 负责套用，电脑端轮询不得双写。
            self._hdr_memory_force_apply = False
            return
        if not self._hdr_memory_enabled() or not getattr(self, "adb_connected", False):
            self._hdr_memory_force_apply = False
            return
        state = getattr(self, "_hdr_last_state", None)
        if state is None:
            self._hdr_memory_force_apply = False
            return
        follow_timer = getattr(self, "_hdr_mode_follow_timer", None)
        if (
            follow_timer is not None
            and callable(getattr(follow_timer, "isActive", None))
            and follow_timer.isActive()
        ) or self._adb_channel_busy():
            self._schedule_hdr_memory_apply()
            return
        bucket = "hdr" if state else "sdr"
        memory = self._get_local_dimming_memory()
        value = memory.get(bucket)
        if not isinstance(value, int):
            self._hdr_memory_force_apply = False
            return
        force_apply = bool(getattr(self, "_hdr_memory_force_apply", False))
        try:
            current = int(self.current_vals.get("picture_local_dimming"))
        except Exception:
            current = None
        if current == value and not force_apply:
            return
        self._hdr_memory_force_apply = False
        state_name = "HDR" if state else "SDR"
        value_name = LOCAL_DIMMING_NAMES.get(value, str(value))
        if getattr(self, "osd", None):
            self.osd.show_hud(f"{state_name} 精密控光", value_name)
        self._set_local_dimming_for_memory(value, f"{state_name} 精密控光记忆: {value_name}")

    def _set_local_dimming_for_memory(self, value, message):
        self._apply_local_dimming(
            value,
            "HDR/SDR 精密控光",
            message,
            require_connection=False,
            optimistic_signal=True,
            note_change=False,
        )

    def _get_local_dimming_memory(self):
        memory = load_settings().get("local_dimming_memory", {})
        result = {}
        for key in ("sdr", "hdr"):
            try:
                value = int(memory.get(key))
                result[key] = max(0, min(3, value))
            except Exception:
                result[key] = None
        return result

    def _save_local_dimming_memory(self, memory):
        update_settings({"local_dimming_memory": memory})
        self._update_hdr_memory_status_label()

    def _ensure_local_dimming_memory_defaults(self):
        memory = self._get_local_dimming_memory()
        try:
            current = int(self.current_vals["picture_local_dimming"])
        except Exception:
            return
        current = max(0, min(3, current))
        changed = False
        for key in ("sdr", "hdr"):
            if not isinstance(memory.get(key), int):
                memory[key] = current
                changed = True
        if changed:
            self._save_local_dimming_memory(memory)

    def _remember_local_dimming_value(self, value, log_change=True, force_bucket=None):
        if not self._hdr_memory_enabled():
            return
        if self.memories_suspended_by_preset():
            # 预设生效期间记忆是冻结的：既不去改设备，也不吸收预设的值 ——
            # 否则停用预设后它会拿一堆预设的值当作"用户偏好"去还原。
            return
        if not log_change:
            return
        try:
            value = max(0, min(3, int(value)))
        except Exception:
            return
        if time.monotonic() < getattr(self, "_local_dimming_memory_suppress_until", 0.0):
            return
        if value == 0 and getattr(self, "_local_dimming_toggle_suspended", False):
            return
        bucket = force_bucket
        if bucket is None and self._ld_memory_on_device():
            adb = getattr(self, "adb", None)
            # 缓存的 ldBucket 只在 PING 时更新，信号刚变过时可能是旧桶，
            # 学档位前先拉一次新鲜的（失败就用缓存值兜底）。
            refresh = getattr(adb, "refresh_daemon_pong", None)
            if callable(refresh):
                try:
                    refresh()
                except Exception:
                    pass
            device_bucket = getattr(adb, "_daemon_ld_bucket", None)
            if device_bucket in ("sdr", "hdr"):
                bucket = device_bucket
        if bucket is None:
            state = getattr(self, "_hdr_last_state", None)
            if state is None:
                state = self._query_windows_hdr_state()
            if state is None:
                return
            bucket = "hdr" if state else "sdr"
        memory = self._get_local_dimming_memory()
        if memory.get(bucket) == value:
            return
        memory[bucket] = value
        self._save_local_dimming_memory(memory)
        if log_change:
            state_name = "HDR" if bucket == "hdr" else "SDR"
            self.log(f"已记忆 {state_name} 精密控光: {LOCAL_DIMMING_NAMES.get(value, value)}")
        if self._ld_memory_on_device():
            # 双向同步：电脑端这次手动改的档位立刻推给 jar，避免随后被
            # jar 按旧值套回，或 jar 的学习回滚电脑端刚记的值。
            self._push_ld_state_to_device(bucket_values={bucket: value})

    def _highlight_btn(self, btn, is_active):
        if isinstance(btn, ToggleButton):
            btn.blockSignals(True)
            btn.setChecked(is_active)
            btn.blockSignals(False)
        else:
            if is_active:
                btn.setStyleSheet("""
                    QPushButton, PushButton {
                        background-color: #0078d4;
                        border: 1px solid #0078d4;
                        color: white;
                        font-weight: bold;
                        border-radius: 5px;
                    }
                    QPushButton:hover, PushButton:hover {
                        background-color: #0086f0;
                        border: 1px solid #0086f0;
                    }
                    QPushButton:pressed, PushButton:pressed {
                        background-color: #006cc0;
                        border: 1px solid #006cc0;
                    }
                """)
            else:
                btn.setStyleSheet("")

    def _highlight_mode(self, mode):
        try:
            mode_int = int(mode)
        except Exception:
            mode_int = mode
        if mode is not None:
            record_primary = getattr(self, "_record_stable_primary_picture_mode", None)
            if callable(record_primary):
                record_primary(mode_int)
        for m, btn in getattr(self, "mode_btns", {}).items():
            group = PICTURE_MODE_GROUPS.get(m, {m})
            self._highlight_btn(btn, mode_int in group or str(m) == str(mode))
        self._update_picture_mode_hint(mode_int)
        self._update_hdr_tone_mapping_visibility(mode_int)
        self._update_freesync_memory_status_label()

    def _picture_mode_group_name(self, mode):
        for primary, name in ((14, "标准"), (10, "游戏"), (9, "电影")):
            if mode in PICTURE_MODE_GROUPS.get(primary, {primary}):
                return name
        return None

    def _active_picture_scene_mode(self):
        current_vals = getattr(self, "current_vals", {})
        try:
            scenario = int(current_vals.get("picture_preset_scenario"))
        except (TypeError, ValueError):
            scenario = None
        if scenario not in (None, 0):
            return scenario
        try:
            return int(current_vals.get("picture_mode"))
        except (TypeError, ValueError):
            return scenario

    def _is_game_mode_active(self):
        current_vals = getattr(self, "current_vals", {})
        return any(
            is_game_picture_mode(current_vals.get(key))
            for key in ("picture_mode", "picture_preset_scenario")
        )

    def _update_game_mode_hint(self):
        label = getattr(self, "game_mode_hint_label", None)
        if not label:
            return
        current_vals = getattr(self, "current_vals", {})
        mode_known = any(
            current_vals.get(key) not in (None, "", "null", "N/A")
            for key in ("picture_mode", "picture_preset_scenario")
        )
        if not mode_known:
            label.setText("当前画面模式未知；高亮值尚未确认是否生效。")
            label.setStyleSheet(warning_hint_style())
        elif DisplayFeaturesMixin._is_game_mode_active(self):
            label.setText("当前为游戏模式；下方高亮为当前生效值。")
            FluentStyleSheet.LABEL.apply(label)
        else:
            label.setText("当前不是游戏模式；下方高亮为记忆值，功能当前未生效。")
            label.setStyleSheet(warning_hint_style())

    def _update_hdr_tone_mapping_visibility(self, mode=None):
        card = getattr(self, "hdr_tone_mapping_card", None)
        if not card:
            return
        if mode is None:
            mode = DisplayFeaturesMixin._active_picture_scene_mode(self)
        visible = is_hdr_tone_mapping_picture_mode(mode)
        card.setVisible(visible)

    def _update_picture_mode_hint(self, mode):
        label = getattr(self, "picture_mode_hint_label", None)
        if not label:
            return
        self._last_picture_mode_hint_value = mode

        if is_screen_off_online(getattr(self, "current_vals", {})):
            label.setText("当前场景：息屏中（已暂停同步）")
            label.setStyleSheet(warning_hint_style())
            return

        try:
            mode_int = int(mode)
        except Exception:
            mode_int = None

        if mode_int is None:
            label.setText(f"当前场景：未知（{mode}）")
            label.setStyleSheet(warning_hint_style())
            return

        group_name = self._picture_mode_group_name(mode_int)
        if group_name:
            detail_name = PICTURE_SCENE_NAMES.get(mode_int, group_name)
            label.setText(f"当前场景：{detail_name}（{mode_int}）")
            FluentStyleSheet.LABEL.apply(label)
            return

        scene_name = PICTURE_SCENE_NAMES.get(mode_int)
        if scene_name:
            label.setText(f"当前场景：{scene_name}（{mode_int}）")
            FluentStyleSheet.LABEL.apply(label)
        else:
            label.setText(f"当前场景：未知场景（{mode_int}），不匹配上方模式按钮")
            label.setStyleSheet(warning_hint_style())

    def _set_mode(self, val, name):
        if not self.check_connection(): return
        cancel_follow = getattr(self, "_cancel_pending_hdr_mode_follow", None)
        if callable(cancel_follow):
            cancel_follow()
        cancel_slot = getattr(self, "_cancel_pending_hdr_preset_slot", None)
        if callable(cancel_slot):
            cancel_slot()
        target_val = resolve_target_picture_mode(val, is_hdr=DisplayFeaturesMixin._scene_is_hdr(self))
        target_label = PICTURE_SCENE_NAMES.get(target_val, name)
        self._mark_adb_busy(3.0)
        self._picture_mode_switch_seq += 1
        seq = self._picture_mode_switch_seq
        previous = self._take_control_previous("picture_mode")

        def operation():
            self.adb.put("picture_mode", str(target_val), check=True)

        def success():
            self._note_picture_change()
            self.current_vals["picture_mode"] = target_val
            self.current_vals.pop("picture_preset_scenario", None)
            self._highlight_mode(target_val)
            self.log(f"模式: {target_label}")
            self._page_loaded.discard("picturePage")
            self._reconcile_crosshair_mode_state()
            QTimer.singleShot(1200, lambda seq=seq, val=target_val: self._refresh_picture_page_after_mode_switch(seq, val))

        def failure():
            self._restore_control_state("picture_mode", previous)

        self._run_adb_action("画面模式", operation, success, failure)

    def _refresh_picture_page_after_mode_switch(self, seq, expected_mode):
        if seq != getattr(self, "_picture_mode_switch_seq", 0):
            return
        if not getattr(self, "adb_connected", False):
            return
        if str(self.current_vals.get("picture_mode")) != str(expected_mode):
            return
        if "picturePage" in self._page_loading:
            QTimer.singleShot(500, lambda seq=seq, expected_mode=expected_mode: self._refresh_picture_page_after_mode_switch(seq, expected_mode))
            return
        self._page_loaded.discard("picturePage")
        self._refresh_page_data("picturePage")

    def _reset_current_mode(self):
        if not self.check_connection(): return
        cur = DisplayFeaturesMixin._active_picture_scene_mode(self)
        if cur is None:
            cur = self.current_vals.get("picture_mode")
        try:
            cur_int = int(cur)
        except (TypeError, ValueError):
            cur_int = None
        mode_name = None
        if cur_int is not None:
            mode_name = PICTURE_SCENE_NAMES.get(cur_int) or getattr(self, "_MODE_NAMES", {}).get(cur_int) or self._picture_mode_group_name(cur_int)
        if not mode_name:
            self.log("无法获取当前模式")
            return
        w = MessageBox("恢复默认设置", f"你确定要恢复当前模式：{mode_name} 的默认设置吗？", self)
        accepted = w.exec()
        w.deleteLater()
        if accepted:
            self._mark_adb_busy(4.0)
            is_sub_scenario = cur_int in {
                25, 26, 27, 28, 29, 30, 31, 32, 33, 34,
                64, 65, 66, 67, 68, 69, 70, 71, 72, 73,
            }

            def operation():
                with self.adb.transaction():
                    self.adb.jni_set("g_fusion_picture__pic_reset_def_bypicmode", 0, check=True)
                    if is_sub_scenario:
                        # MTK 底层 reset_def_bypicmode 重置完当前子场景参数后会把 mode 跳回主模式(个人设定)，
                        # 紧接着写回原 mode/preset_scenario 即可留在已恢复默认的当前子场景内。
                        time.sleep(0.35)
                        self.adb.put("picture_mode", str(cur_int), check=True)
                        self.adb.put("picture_preset_scenario", str(cur_int), check=True)
                    self.adb.refresh_pq(check=True)

            def success():
                self._note_picture_change()
                self.log(f"已恢复 {mode_name} 模式默认设置，等待生效...")
                self._page_loaded.discard("picturePage")
                QTimer.singleShot(3000, lambda: self._refresh_page_data("picturePage"))

            self._run_adb_action("恢复画面默认设置", operation, success)

    def _optimistic_highlight(self, key, val):
        if key in self.state_buttons:
            for v, btn in self.state_buttons[key].items():
                self._highlight_btn(btn, str(v) == str(val))
        if key == "picture_color_temperature":
            self._update_color_gain_visibility(val)

    def _update_color_gain_visibility(self, color_temp=None):
        is_custom = str(color_temp if color_temp is not None else self.current_vals.get("picture_color_temperature")) == str(CUSTOM_COLOR_TEMP_VALUE)
        for card in getattr(self, "color_gain_cards", []):
            card.setVisible(is_custom)

    def _set(self, k, v, m):
        if not self.check_connection(): return
        self._mark_adb_busy(2.5)
        previous = self._take_control_previous(k)

        def operation():
            with _batch_tx(self.adb):
                if k == "mitv.tvplayer.hdmi.last.source":
                    set_source_fn = getattr(self.adb, "set_input_source", None)
                    if callable(set_source_fn):
                        set_source_fn(int(v), check=True)
                    else:
                        self.adb.shell("am force-stop com.xiaomi.mitv.tvplayer", check=True)
                        self.adb.shell(f"am start -a com.xiaomi.mitv.tvplayer.EXTSRC_PLAY -n com.xiaomi.mitv.tvplayer/.ExternalSourceActivity --ei input {v} -f 0x10000000", check=True)
                else:
                    self.adb.put(k, str(v), check=True)
                self.adb.refresh_pq(check=True)

        def success():
            self.log(m)
            self.current_vals[k] = v
            if k in MONITOR_MENU_KEYS:
                self._note_picture_change()
            self._optimistic_highlight(k, v)
            if k == "mitv.tvplayer.hdmi.last.source":
                self.source_var_text = self._source_names.get(v, f"未知 ({v})")
                self.source_label.setText(self.source_var_text)
                self._start_source_polling()
                refresh_pages = getattr(self, "_refresh_pages", None)
                if callable(refresh_pages):
                    refresh_pages(("picturePage", "gamePage"), delay_ms=800, force=True)

        def failure():
            self._restore_control_state(k, previous)

        self._run_adb_action(m.split(":", 1)[0], operation, success, failure)

    def _switch_source_if_not_displayed(self, val, m):
        """点到与当前记录相同的信号源时，先查前台：仅在非信号源画面（如内置 App）时才切回。"""
        if not self.check_connection():
            return
        k = "mitv.tvplayer.hdmi.last.source"
        previous = self._take_control_previous(k)
        skipped = [False]

        def operation():
            checker = getattr(self.adb, "is_displaying_external_source", None)
            is_external = checker() if callable(checker) else None
            if is_external is not False:
                skipped[0] = True
                return
            self._mark_adb_busy(2.5)
            with _batch_tx(self.adb):
                set_source_fn = getattr(self.adb, "set_input_source", None)
                if callable(set_source_fn):
                    set_source_fn(int(val), check=True)
                else:
                    self.adb.shell("am force-stop com.xiaomi.mitv.tvplayer", check=True)
                    self.adb.shell(
                        f"am start -a com.xiaomi.mitv.tvplayer.EXTSRC_PLAY -n com.xiaomi.mitv.tvplayer/.ExternalSourceActivity --ei input {val} -f 0x10000000",
                        check=True,
                    )
                self.adb.refresh_pq(check=True)

        def success():
            if skipped[0]:
                return
            self.log(m)
            self.current_vals[k] = val
            self._optimistic_highlight(k, val)
            self.source_var_text = self._source_names.get(val, f"未知 ({val})")
            self.source_label.setText(self.source_var_text)
            self._start_source_polling()
            refresh_pages = getattr(self, "_refresh_pages", None)
            if callable(refresh_pages):
                refresh_pages(("picturePage", "gamePage"), delay_ms=800, force=True)

        def failure():
            if skipped[0]:
                return
            self._restore_control_state(k, previous)

        self._run_adb_action(m.split(":", 1)[0], operation, success, failure)

    def _get_sound_output(self, check=False):
        """读取当前声音输出设备并规范化（3 兼容归类到 8）。"""
        raw = self.adb.get(SOUND_OUTPUT_SETTINGS_KEY, check=check)
        return normalize_sound_output_value(raw)

    def set_sound_output(self, value, name=None):
        """切换声音输出设备，同步更新持久化键值、界面状态与当前激活预设。"""
        state_key = SOUND_OUTPUT_SETTINGS_KEY
        previous = self._take_control_previous(state_key)
        if not self.check_connection():
            self._restore_control_state(state_key, previous)
            return
        device_id = parse_sound_output_value(value)
        if device_id is None or device_id not in SOUND_OUTPUT_VALID_VALUES:
            self._restore_control_state(state_key, previous)
            self.log(f"不支持的声音输出设备: {value}")
            return

        display_val = normalize_sound_output_value(device_id)
        label_name = name or format_sound_output_label(display_val)
        self._mark_adb_busy(2.5)

        def operation():
            with _batch_tx(self.adb):
                self.adb.check_and_heal_jar()
                self.adb.set_sound_output(device_id, check=True)
                self.adb.put(state_key, str(device_id), check=True)

        def success():
            self._note_picture_change()
            self.log(f"声音输出: {label_name}")
            self.current_vals[state_key] = display_val
            self._optimistic_highlight(state_key, display_val)
            sound_label = getattr(self, "sound_output_label", None)
            if sound_label is not None:
                sound_label.setText(format_sound_output_label(display_val))
            start_poll = getattr(self, "_start_source_polling", None)
            if callable(start_poll):
                start_poll()

        def failure():
            self._restore_control_state(state_key, previous)

        self._run_adb_action("声音输出", operation, success, failure)

    _set_sound_output = set_sound_output

    def set_media_volume(self, value, unmute_first=None):
        """绝对设置显示器媒体音量（0~100）。"""
        if not self.check_connection():
            return
        target = max(0, min(100, int(value)))
        prev_muted = bool(self.current_vals.get("media_muted", 0))
        should_unmute = prev_muted if unmute_first is None else bool(unmute_first)
        previous = self._take_control_previous("volume_music_speaker")
        prev_mute_raw = self.current_vals.get("media_muted")

        self.current_vals["volume_music_speaker"] = target
        emitted = {"volume_music_speaker": target}
        if should_unmute:
            self.current_vals["media_muted"] = 0
            emitted["media_muted"] = 0
        self.values_signal.emit(emitted)
        self._mark_adb_busy(1.5)

        def operation():
            show_ui = bool(load_settings().get("show_volume_osd", False))
            with self.adb.transaction():
                self.adb.set_media_volume(target, unmute_first=should_unmute, show_ui=show_ui, check=True)

        def success():
            self._note_picture_change()
            self.log(f"音量: {target}")

        def failure():
            rollback = {}
            if previous is not None:
                self.current_vals["volume_music_speaker"] = previous
                rollback["volume_music_speaker"] = previous
            if prev_mute_raw is not None:
                self.current_vals["media_muted"] = prev_mute_raw
                rollback["media_muted"] = prev_mute_raw
            if rollback:
                self.values_signal.emit(rollback)

        self._run_adb_action("音量", operation, success, failure)

    def toggle_media_mute(self, muted=None, show_hud=False):
        """切换或设置显示器媒体静音状态。"""
        if not self.check_connection():
            return
        if muted is None and "media_muted" not in self.current_vals:
            if getattr(self, "_media_mute_resolving", False):
                return
            self._media_mute_resolving = True
            state = {}

            def resolve_op():
                with self.adb.transaction():
                    state["muted"] = bool(self.adb.media_muted(check=True))

            def resolve_ok():
                self._media_mute_resolving = False
                cur = 1 if state.get("muted") else 0
                self.current_vals["media_muted"] = cur
                self.values_signal.emit({"media_muted": cur})
                self.toggle_media_mute(muted=not bool(cur), show_hud=show_hud)

            def resolve_fail():
                self._media_mute_resolving = False

            self._run_adb_action("读取静音状态", resolve_op, resolve_ok, resolve_fail)
            return

        target_muted = (not bool(self.current_vals.get("media_muted", 0))) if muted is None else bool(muted)
        target_val = 1 if target_muted else 0
        prev_mute_raw = self.current_vals.get("media_muted")
        self.current_vals["media_muted"] = target_val
        self.values_signal.emit({"media_muted": target_val})
        if show_hud and getattr(self, "osd", None):
            self.osd.show_hud("静音", "开" if target_muted else "关")
        self._mark_adb_busy(1.5)

        def operation():
            show_ui = bool(load_settings().get("show_volume_osd", False))
            with self.adb.transaction():
                self.adb.set_media_muted(target_muted, show_ui=show_ui, check=True)

        def success():
            self._note_picture_change()
            self.log(f"静音: {'开' if target_muted else '关'}")

        def failure():
            self._restore_control_state(
                "media_muted", prev_mute_raw, emit_signal=(prev_mute_raw is not None)
            )

        self._run_adb_action("静音", operation, success, failure)

    def _confirm_switch_to_game_mode(self, feature_name):
        w = MessageBox(
            "需要游戏模式",
            f"当前不是游戏模式，{feature_name}的设置只能在游戏模式下生效。\n\n是否切换到游戏模式并继续？",
            self,
        )
        accepted = w.exec()
        w.deleteLater()
        return bool(accepted)

    def _confirm_game_feature_dependency(self, feature_name, dependency_name):
        w = MessageBox(
            "需要开启前置功能",
            f"{feature_name}需要先启用{dependency_name}才能生效。\n\n是否同时启用{dependency_name}？",
            self,
        )
        accepted = w.exec()
        w.deleteLater()
        return bool(accepted)

    def _active_game_picture_mode(self):
        current_vals = getattr(self, "current_vals", {})
        for key in ("picture_mode", "picture_preset_scenario"):
            raw = current_vals.get(key)
            if is_game_picture_mode(raw):
                return int(raw)
        return 10

    def _set_game_feature(self, key, value, message, retrigger_game_mode=False, on_success=None):
        if not self.check_connection():
            return
        previous = self.current_vals.get(key, 0)
        previous_values = {key: previous}
        game_mode_active = DisplayFeaturesMixin._is_game_mode_active(self)
        switch_to_game = value != 0 and not game_mode_active
        restore_game_mode = (
            DisplayFeaturesMixin._active_game_picture_mode(self)
            if (retrigger_game_mode and game_mode_active)
            else 10
        )
        feature_name = message.split(":", 1)[0]
        if switch_to_game:
            if not DisplayFeaturesMixin._confirm_switch_to_game_mode(self, feature_name):
                self._optimistic_highlight(key, previous)
                return

        updates = {}
        dependency = _GAME_FEATURE_DEPENDENCIES.get(key) if value != 0 else None
        if dependency:
            dependency_key, dependency_value, dependency_name = dependency
            try:
                dependency_enabled = int(self.current_vals.get(dependency_key, 0)) != 0
            except (TypeError, ValueError):
                dependency_enabled = False
            if not dependency_enabled:
                if not DisplayFeaturesMixin._confirm_game_feature_dependency(
                    self, feature_name, dependency_name,
                ):
                    self._optimistic_highlight(key, previous)
                    return
                previous_values[dependency_key] = self.current_vals.get(dependency_key, 0)
                updates[dependency_key] = dependency_value
        updates[key] = value

        target_game_mode = resolve_target_picture_mode(
            10, is_hdr=DisplayFeaturesMixin._scene_is_hdr(self)
        )
        bounce_std_mode = 18 if is_hdr_tone_mapping_picture_mode(restore_game_mode) else 14
        self._mark_adb_busy(3.0 if switch_to_game else 2.5)
        if switch_to_game:
            self._picture_mode_switch_seq = getattr(self, "_picture_mode_switch_seq", 0) + 1

        def operation():
            with _batch_tx(self.adb):
                for setting, setting_value in updates.items():
                    self.adb.put(setting, str(setting_value), check=True)
                if switch_to_game:
                    self.adb.put("picture_mode", str(target_game_mode), check=True)
                elif retrigger_game_mode and game_mode_active:
                    self.adb.refresh_game_ui(check=True)
                else:
                    self.adb.refresh_pq(check=True)

        def success():
            self.current_vals.update(updates)
            for setting, setting_value in updates.items():
                self._optimistic_highlight(setting, setting_value)
            if callable(on_success):
                on_success()
            if hasattr(self, "_note_picture_change"):
                self._note_picture_change()
            self.log(message)
            if switch_to_game:
                self.current_vals["picture_mode"] = target_game_mode
                self.current_vals.pop("picture_preset_scenario", None)
                self._highlight_mode(target_game_mode)
                self._update_game_mode_hint()
                self.log(f"已切换到{PICTURE_SCENE_NAMES.get(target_game_mode, '游戏')}模式")
                self._refresh_pages(("picturePage", "gamePage"), delay_ms=1200, force=True)

        def failure():
            self.current_vals.update(previous_values)
            for setting, setting_value in previous_values.items():
                self._optimistic_highlight(setting, setting_value)

        self._run_adb_action(message.split(":", 1)[0], operation, success, failure)

    def _jni(self, jk, v, sk, m, osd_sk=None):
        if not self.check_connection(): return
        self._mark_adb_busy(2.5)
        previous = self._take_control_previous(sk)

        def operation():
            with _batch_tx(self.adb):
                self.adb.jni_set(jk, v, check=True)
                self.adb.put(sk, str(v), check=True)
                if osd_sk:
                    self.adb.put(osd_sk, str(v), check=True)
                self.adb.refresh_pq(check=True)

        def success():
            self._note_picture_change()
            self.log(m)
            self.current_vals[sk] = v
            if osd_sk:
                self.current_vals[osd_sk] = v
            self._optimistic_highlight(sk, v)
            if sk == "picture_local_dimming":
                self._local_dimming_toggle_suspended = False
                self._local_dimming_memory_suppress_until = 0.0
                self._remember_local_dimming_value(v)

        def failure():
            extra = (osd_sk,) if osd_sk else ()
            self._restore_control_state(sk, previous, extra_keys=extra)

        self._run_adb_action(m.split(":", 1)[0], operation, success, failure)

    def _read_memc_live_mode(self):
        if hasattr(self.adb, "get"):
            raw = self.adb.get("picture_mode", check=True)
            if raw not in (None, "", "null", "N/A"):
                try:
                    return int(str(raw).strip())
                except (TypeError, ValueError):
                    pass
        return getattr(self, "current_vals", {}).get("picture_mode")

    def _read_memc_condition_state(self):
        live_settings = dict(getattr(self, "current_vals", {}))
        cond_keys = ("picture_mode", "picture_preset_scenario", "mitv.tvplayer.hdmi.last.source")
        if _is_daemon_adb(self.adb) and callable(getattr(self.adb, "daemon_query", None)):
            try:
                snap = self.adb.daemon_query(
                    settings_keys=cond_keys,
                    jni_keys=MEMC_CONDITION_JNI_KEYS,
                    check=False,
                )
            except Exception:
                snap = None
            if snap is not None:
                for key, raw in (snap.get("settings") or {}).items():
                    if raw in (None, "", "null", "N/A"):
                        continue
                    try:
                        live_settings[key] = int(raw)
                    except (TypeError, ValueError):
                        live_settings[key] = raw
                return live_settings, dict(snap.get("jni") or {})
        if hasattr(self.adb, "shell"):
            try:
                keys_str = " ".join(cond_keys)
                out = self.adb.shell(
                    f"for k in {keys_str}; do echo $k=$(settings get global $k); done",
                    check=False,
                )
                for line in str(out or "").splitlines():
                    key, sep, raw = line.strip().partition("=")
                    if not sep or not key or raw in ("", "null", "N/A"):
                        continue
                    try:
                        live_settings[key] = int(raw)
                    except (TypeError, ValueError):
                        live_settings[key] = raw
            except Exception:
                pass
        elif hasattr(self.adb, "get"):
            for key in cond_keys:
                try:
                    raw = self.adb.get(key, check=False)
                except Exception:
                    raw = None
                if raw not in (None, "", "null", "N/A"):
                    try:
                        live_settings[key] = int(str(raw).strip())
                    except (TypeError, ValueError):
                        live_settings[key] = raw

        live_jni = {}
        if hasattr(self.adb, "jni_batch_get"):
            try:
                live_jni = self.adb.jni_batch_get(MEMC_CONDITION_JNI_KEYS, check=False) or {}
            except Exception:
                live_jni = {}
        return live_settings, live_jni

    def _show_memc_blocked_dialog(self, title, body, target_val):
        if isinstance(self, QWidget):
            w = MessageBox(title, body, self)
            w.yesButton.setText("切至电影模式并开启")
            w.cancelButton.setText("知道了")
            accepted = bool(w.exec())
            w.deleteLater()
            if accepted:
                self._switch_to_cinema_and_enable_memc(target_val)
            return
        sig = getattr(self, "message_signal", None)
        if sig is not None:
            sig.emit("warn", title, body)

    def _present_memc_condition_dialog(self, report, target_val):
        title, body = format_memc_condition_dialog(report, target_val)
        if report.case == "A":
            self._show_memc_blocked_dialog(title, body, target_val)
        elif report.case == "B":
            sig = getattr(self, "message_signal", None)
            if sig is not None:
                sig.emit("info", title, body)

    def _switch_to_cinema_and_enable_memc(self, target_val):
        if not self.check_connection():
            return
        target_val = int(target_val)
        target_name = format_memc_label(target_val)
        cinema_mode = resolve_target_picture_mode(
            9, is_hdr=DisplayFeaturesMixin._scene_is_hdr(self)
        )
        cinema_label = PICTURE_SCENE_NAMES.get(cinema_mode, "电影")
        self._mark_adb_busy(3.5)
        self._picture_mode_switch_seq = getattr(self, "_picture_mode_switch_seq", 0) + 1

        def operation():
            with self.adb.transaction():
                self.adb.put("picture_mode", str(cinema_mode), check=True)
                time.sleep(1.2)
                write_memc_value(self.adb, cinema_mode, target_val)

        def success():
            self._note_picture_change()
            self.current_vals["picture_mode"] = cinema_mode
            self.current_vals.pop("picture_preset_scenario", None)
            self.current_vals[MEMC_SETTINGS_KEY] = target_val
            self._highlight_mode(cinema_mode)
            self._optimistic_highlight(MEMC_SETTINGS_KEY, target_val)
            self.log(f"已切至{cinema_label}模式并开启运动补偿: {target_name}")
            if hasattr(self, "_refresh_pages"):
                self._refresh_pages(("picturePage",), delay_ms=600, force=True)

        self._run_adb_action("切换电影模式并开启运动补偿", operation, success)

    def _read_memc_host_refresh_rate(self):
        try:
            configured = load_settings().get("hdr_target_display_id") or ""
        except Exception:
            configured = ""
        target_name = getattr(self, "_hdr_target_device_name", None)
        return query_target_display_refresh_rate(
            configured_id=configured,
            target_device_name=target_name,
        )

    def _set_memc(self, val, name=None):
        if not self.check_connection():
            return
        val = int(val)
        name = name or format_memc_label(val)
        self._mark_adb_busy(2.5)
        previous = self._take_control_previous(MEMC_SETTINGS_KEY)
        host_refresh_hz = None if val == 0 else self._read_memc_host_refresh_rate()
        outcome = {}

        def operation():
            with self.adb.transaction():
                if val == 0:
                    mode = self._read_memc_live_mode()
                    write_memc_value(self.adb, mode, 0)
                    outcome["mode"] = mode
                    outcome["case"] = "off"
                    return
                live_settings, live_jni = self._read_memc_condition_state()
                report = evaluate_memc_conditions(
                    live_settings,
                    live_jni,
                    host_refresh_hz=host_refresh_hz,
                )
                outcome["report"] = report
                outcome["live_settings"] = live_settings
                outcome["mode"] = report.mode
                outcome["case"] = report.case
                if report.case == "A":
                    return
                write_memc_value(self.adb, report.mode, val)

        def success():
            if outcome.get("case") == "A":
                self._restore_control_state(MEMC_SETTINGS_KEY, previous)
                self.log(f"运动补偿: 当前模式不支持开启（已拦截切换为 {name}）")
                self._present_memc_condition_dialog(outcome["report"], val)
                return

            self._note_picture_change()
            self.log(f"运动补偿: {name}")
            self.current_vals[MEMC_SETTINGS_KEY] = val
            self._optimistic_highlight(MEMC_SETTINGS_KEY, val)
            if outcome.get("case") == "B":
                self._present_memc_condition_dialog(outcome["report"], val)

        def failure():
            self._restore_control_state(MEMC_SETTINGS_KEY, previous)

        self._run_adb_action("运动补偿", operation, success, failure)

    def _set_hdr_tone_mapping(self, ui_value, name):
        if not self.check_connection():
            return
        mtk_value = HDR_TONE_MAPPING_UI_TO_MTK.get(ui_value)
        if mtk_value is None:
            return

        self._mark_adb_busy(2.5)
        state_key = "settings_display_hdr_color_tone"
        previous = self._take_control_previous(state_key)

        def operation():
            with _batch_tx(self.adb):
                self.adb.check_and_heal_jar()
                self.adb.hdr_tone_mapping(mtk_value, check=True)
                self.adb.put("picture_hdr_tone_mapping", str(mtk_value), check=True)
                self.adb.put(state_key, str(ui_value), check=True)
                self.adb.refresh_pq(check=True)

        def success():
            self._note_picture_change()
            self.log(f"HDR 色调映射: {name}")
            self.current_vals["picture_hdr_tone_mapping"] = mtk_value
            self.current_vals[state_key] = ui_value
            self._optimistic_highlight(state_key, ui_value)

        def failure():
            self._restore_control_state(state_key, previous)

        self._run_adb_action("HDR 色调映射", operation, success, failure)

    def _set_color_temp(self, jv, sv, m):
        if not self.check_connection(): return
        self._mark_adb_busy(2.5)
        previous = self._take_control_previous("picture_color_temperature")

        def operation():
            with _batch_tx(self.adb):
                self.adb.jni_set("g_video__clr_temp", jv, check=True)
                self.adb.put("picture_color_temperature", str(jv), check=True)
                self.adb.refresh_pq(check=True)

        def success():
            self._note_picture_change()
            self.log(m)
            self.current_vals["picture_color_temperature"] = sv
            self._optimistic_highlight("picture_color_temperature", sv)

        def failure():
            self._restore_control_state("picture_color_temperature", previous)

        self._run_adb_action("色温", operation, success, failure)

    def _set_color_gain(self, title, settings_key, jni_key, value):
        gain_keys = ("picture_red_gain", "picture_green_gain", "picture_blue_gain")
        previous_temp = self._take_control_previous("picture_color_temperature")
        previous_values = {key: self._take_control_previous(key) for key in gain_keys}
        if not self.check_connection():
            for key, prev in previous_values.items():
                if prev is None:
                    self.current_vals.pop(key, None)
                else:
                    self.current_vals[key] = prev
            self._restore_control_state("picture_color_temperature", previous_temp)
            restored = {k: v for k, v in previous_values.items() if v is not None}
            if restored and getattr(self, "values_signal", None) is not None:
                self.values_signal.emit(restored)
            return

        self._mark_adb_busy(3.0)
        was_custom = str(previous_temp) == str(CUSTOM_COLOR_TEMP_VALUE)
        target_gain = max(524, min(1524, int(value)))

        if not was_custom:
            self.current_vals["picture_color_temperature"] = CUSTOM_COLOR_TEMP_VALUE
            self._optimistic_highlight("picture_color_temperature", CUSTOM_COLOR_TEMP_VALUE)

        known_gains = {settings_key: target_gain}
        for key in gain_keys:
            if key == settings_key:
                continue
            if key in self.current_vals:
                try:
                    known_gains[key] = max(524, min(1524, int(self.current_vals[key])))
                except Exception:
                    pass
        missing_keys_to_resolve = [key for key in gain_keys if key not in known_gains]

        sliders = getattr(self, "sliders", {})
        slider_fallbacks = {}
        for key, slider_name in (
            ("picture_red_gain", "red_gain"),
            ("picture_green_gain", "green_gain"),
            ("picture_blue_gain", "blue_gain"),
        ):
            if slider_name in sliders:
                try:
                    slider_fallbacks[key] = sliders[slider_name][0].value()
                except Exception:
                    pass

        self.current_vals[settings_key] = target_gain
        if getattr(self, "values_signal", None) is not None:
            self.values_signal.emit({settings_key: target_gain})

        outcome = {}

        def operation():
            resolved = {}
            for key in missing_keys_to_resolve:
                try:
                    queried = int(self.query_setting_or_jni(key, check=False))
                except Exception:
                    queried = 0
                if 524 <= queried <= 1524:
                    gain_val = queried
                else:
                    fb = slider_fallbacks.get(key, 1024)
                    try:
                        gain_val = max(524, min(1524, int(fb)))
                    except Exception:
                        gain_val = 1024
                resolved[key] = gain_val
            outcome["resolved"] = resolved
            final_gains = {**resolved, **known_gains}
            with _batch_tx(self.adb):
                if not was_custom:
                    custom_mtk = XIAOMI_TO_MTK_COLOR_TEMP[CUSTOM_COLOR_TEMP_VALUE]
                    self.adb.jni_set("g_video__clr_temp", custom_mtk, check=True)
                    self.adb.put("picture_color_temperature", str(custom_mtk), check=True)
                self.adb.jni_set_color_gains(
                    final_gains["picture_red_gain"],
                    final_gains["picture_green_gain"],
                    final_gains["picture_blue_gain"],
                    check=True,
                )
                self.adb.put(settings_key, str(target_gain), check=True)
                self.adb.refresh_pq(check=True)

        def success():
            resolved = outcome.get("resolved") or {}
            if resolved:
                self.current_vals.update(resolved)
                if getattr(self, "values_signal", None) is not None:
                    self.values_signal.emit(resolved)
            self._note_picture_change()
            self.log(f"{title}: {target_gain}")

        def failure():
            for key, prev in previous_values.items():
                if prev is None:
                    self.current_vals.pop(key, None)
                else:
                    self.current_vals[key] = prev
            self._restore_control_state("picture_color_temperature", previous_temp)
            restored = {key: val for key, val in previous_values.items() if val is not None}
            if previous_temp is not None:
                restored["picture_color_temperature"] = previous_temp
            if restored and getattr(self, "values_signal", None) is not None:
                self.values_signal.emit(restored)

        self._run_adb_action(title, operation, success, failure)

    def _fs(self, v):
        # 用户在游戏模式下的主动选择同步进记忆：仅在确认并写入成功后落盘。
        def _commit_memory():
            if v == 0:
                self._clear_crosshair_memory()
            else:
                self._save_crosshair_memory(v)

        self._set_game_feature(
            "front_sight_index",
            v,
            f"准星: {'关' if v == 0 else v}",
            retrigger_game_mode=True,
            on_success=_commit_memory,
        )

    def _get_input_source(self, check=False):
        """获取当前输入源"""
        return self.adb.get("mitv.tvplayer.hdmi.last.source", check=check)

    def _320(self, on, origin="manual", *, manual_token=None):
        if not self._manual_320_token_is_current(manual_token):
            self._end_manual_320(manual_token)
            return
        previous = self._take_control_previous("mode_320")
        if origin == "manual":
            try:
                manual_token = self._begin_manual_320(on)
            except Exception as exc:
                self._restore_control_state("mode_320", previous)
                self.log(f"320Hz 手动交接失败，操作已取消：{exc}")
                return
        ended = False

        def end_manual():
            nonlocal ended
            if not ended:
                ended = True
                self._end_manual_320(manual_token)

        try:
            if getattr(self, "_cleanup_done", False) or not self.check_connection():
                try:
                    self._restore_control_state("mode_320", previous)
                finally:
                    end_manual()
                return
            self._mark_adb_busy(2.5)
            self._suppress_display_change_refresh(3.0)
        except Exception:
            end_manual()
            raise
        outcome = {}

        def operation():
            with _batch_tx(
                self.adb,
                prefetch_settings=("mitv.tvplayer.hdmi.last.source",),
                prefetch_jni=(
                    "g_fusion_picture__hdmi_edid_version",
                    "g_video__freesync_switch",
                ),
            ):
                if not self._manual_320_token_is_current(manual_token):
                    outcome["stale"] = True
                    return
                src = str(self._get_input_source(check=True)).strip()
                if src in ("29", "30"):
                    self.adb.jni_set("g_fusion_picture__dp_edid_version", 3 if on else 2, check=True)
                else:
                    edid_raw, fs_raw = read_hdmi_edid_and_freesync(self.adb, check=True)
                    if edid_raw is None and fs_raw is None:
                        fs_on = self.current_vals.get("freesync") == 1
                        fs_int = 3 if fs_on else 0
                    else:
                        fs_on = parse_hdmi_edid_flags(edid_raw, fs_raw)[1] == 1
                        fs_int = parse_hdmi_edid_int(fs_raw)
                    desired_fs = 3 if fs_on else 0
                    if fs_int != desired_fs:
                        self.adb.jni_set("g_video__freesync_switch", desired_fs, check=True)
                    self.adb.jni_set(
                        "g_fusion_picture__hdmi_edid_version",
                        hdmi_edid_for(on, fs_on),
                        check=True,
                    )
                self.adb.refresh_pq(check=True)

        def success():
            try:
                if outcome.get("stale") or not self._manual_320_token_is_current(manual_token):
                    return
                self.log(f"320Hz: {'开' if on else '关'}")
                self.current_vals["mode_320"] = 1 if on else 0
                self._note_picture_change()
                self._optimistic_highlight("mode_320", 1 if on else 0)
                # 切换 EDID 版本会连带影响刷新率 / FreeSync / 画面参数，延迟刷新画面页和游戏页以回读真实值
                self._refresh_pages(("picturePage", "gamePage"), delay_ms=1500, force=True)
            finally:
                end_manual()

        def failure():
            try:
                if self._manual_320_token_is_current(manual_token):
                    self._restore_control_state("mode_320", previous)
            finally:
                end_manual()

        try:
            self._run_adb_action("320Hz", operation, success, failure)
        except Exception:
            end_manual()
            raise

    def _fsync(self, on):
        previous = self._take_control_previous("freesync")
        if not self.check_connection():
            self._restore_control_state("freesync", previous, emit_signal=True, jni=True)
            return
        self._mark_adb_busy(2.5)
        self._suppress_display_change_refresh(3.0)

        # FreeSync Pro 模式记忆：开启前记录画面模式，关闭时切回（开启后显示器会自动切到游戏模式）
        restore_mode = None
        if self._freesync_mode_memory_enabled() and not self.memories_suspended_by_preset():
            if on:
                # 仅在从关到开时记录，避免重复开启把记忆覆盖成游戏模式
                if previous != 1:
                    self._remember_freesync_previous_mode()
            elif previous == 1:
                restore_mode = self._get_freesync_memory_mode()

        def operation():
            with _batch_tx(
                self.adb,
                prefetch_settings=("mitv.tvplayer.hdmi.last.source",),
                prefetch_jni=(
                    "g_fusion_picture__hdmi_edid_version",
                    "g_video__freesync_switch",
                ),
            ):
                src = str(self._get_input_source(check=True)).strip()
                if src in ("29", "30"):
                    self.adb.jni_set("g_video__dp_adaptive_sync", 1 if on else 0, check=True)
                else:
                    edid_raw, _ = read_hdmi_edid_and_freesync(self.adb, check=True)
                    if edid_raw is None:
                        is_320 = self.current_vals.get("mode_320") == 1
                    else:
                        is_320 = parse_hdmi_edid_flags(edid_raw)[0] == 1
                    self.adb.jni_set("g_video__freesync_switch", 3 if on else 0, check=True)
                    self.adb.jni_set(
                        "g_fusion_picture__hdmi_edid_version",
                        hdmi_edid_for(is_320, on),
                        check=True,
                    )
                self.adb.refresh_pq(check=True)
                # 关闭 FreeSync 且开启模式记忆：先刷新使 FreeSync 关闭生效，再切回开启前的画面模式并刷新
                if not on and restore_mode is not None:
                    self.adb.put("picture_mode", str(restore_mode), check=True)
                    self.adb.refresh_pq(check=True)

        def success():
            self.log(f"FreeSync: {'开' if on else '关'}")
            self.current_vals["freesync"] = 1 if on else 0
            # FreeSync 在预设范围内，手动开关要写回当前预设
            self._note_picture_change()
            self._optimistic_highlight("freesync", 1 if on else 0)
            if not on and restore_mode is not None:
                self.current_vals["picture_mode"] = restore_mode
                self._highlight_mode(restore_mode)
                self.log(f"FreeSync 模式记忆: 已切回 {self._picture_mode_display_name(restore_mode)}")
            # FreeSync 改的是 adaptive sync / EDID 相关开关，开关后刷新画面页和游戏页以回读真实值
            self._refresh_pages(("picturePage", "gamePage"), delay_ms=1500, force=True)

        def failure():
            self._restore_control_state("freesync", previous, emit_signal=True, jni=True)

        self._run_adb_action("FreeSync", operation, success, failure)

    def _screen_light_int(self, key, default):
        try:
            return int(self.current_vals.get(key, default))
        except (TypeError, ValueError):
            return default

    def _commit_screen_light(self, message, updates):
        previous = {key: self._take_control_previous(key) for key in updates}
        if not self.check_connection():
            self._revert_staged_adjustment(previous)
            for key, prev in previous.items():
                self._optimistic_highlight(key, prev)
            return
        self._mark_adb_busy(2.0)
        self.current_vals.update(updates)
        for key, val in updates.items():
            self._optimistic_highlight(key, val)

        mode = self._screen_light_int("atmosphere_light_switcher_pm2", 4)
        illumination = self._screen_light_int("atmosphere_light_illumination", 9)
        color_temp = self._screen_light_int("atmosphere_light_color_temp", 1)
        color_value = self._screen_light_int("atmosphere_light_color_value", 0)

        def operation():
            with _batch_tx(self.adb):
                write_screen_light_values(self.adb, mode, illumination, color_temp, color_value)

        def success():
            self._note_picture_change()
            self.log(message)

        def failure():
            self._revert_staged_adjustment(previous)
            for key, prev in previous.items():
                self._optimistic_highlight(key, prev)

        self._run_adb_action("屏幕灯", operation, success, failure)

    def _set_screen_light_mode(self, val, name):
        self._commit_screen_light(f"屏幕灯模式: {name}", {"atmosphere_light_switcher_pm2": val})

    def _set_screen_light_illumination(self, ui_val):
        raw_val = max(0, min(14, int(ui_val) - 1))
        self._commit_screen_light(f"屏幕灯亮度挡位: {int(ui_val)}", {"atmosphere_light_illumination": raw_val})

    def _set_screen_light_color_temp(self, val, name):
        self._commit_screen_light(
            f"屏幕灯色温: {name}",
            {"atmosphere_light_switcher_pm2": 0, "atmosphere_light_color_temp": val}
        )

    def _set_screen_light_color_value(self, val, name):
        self._commit_screen_light(
            f"屏幕灯颜色: {name}",
            {"atmosphere_light_switcher_pm2": 2, "atmosphere_light_color_value": val}
        )

    def _key(self, kcode):
        if not self.check_connection(): return
        self._mark_adb_busy(1.0)

        def operation():
            self.adb.key(kcode, check=True)

        self._run_adb_action(
            "遥控器按键",
            operation,
            lambda: self.log(f"按键: {kcode}"),
        )
