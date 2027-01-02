"""设备连接、扫描、保活、Guardian 和页面数据加载功能。"""

import os
import subprocess
import sys
import threading
import time

from PyQt6.QtCore import QObject, QTimer, Qt
from PyQt6.QtWidgets import QFileDialog, QSystemTrayIcon, QVBoxLayout, QWidget
from qfluentwidgets import BodyLabel

from .adb import (
    ADB,
    ADB_SERVER_PORT,
    Adb,
    adb_command,
    adb_command_text,
    adb_device_state,
    adb_device_state_label,
    adb_run,
    adb_text_has_disconnected_marker,
    async_run,
    clear_ignored_scan_ips,
    disconnected_status_text,
    ensure_adb_server,
    format_adb_serial,
    is_adb_server_alive,
    is_mitv_model,
    scan_adb,
    unignore_scan_ip,
)
from .core import (
    CONNECTION_MODE_DAEMON,
    GAME_FEATURE_KEYS,
    MONITOR_MENU_KEYS,
    SCREEN_LIGHT_DEFAULTS,
    SCREEN_LIGHT_KEYS,
    GUARDIAN_ACCESSIBILITY,
    GUARDIAN_LEGACY_PACKAGE,
    GUARDIAN_MAIN_ACTIVITY,
    GUARDIAN_PACKAGE,
    HDR_TONE_MAPPING_MTK_TO_UI,
    HDMI_EDID_KNOWN_VALUES,
    MEMC_GAME_JNI_KEY,
    MEMC_JNI_KEY,
    MEMC_SETTINGS_KEY,
    MTK_TO_XIAOMI_COLOR_TEMP,
    SOUND_OUTPUT_SETTINGS_KEY,
    emit_detail_log,
    format_connection_mode_label,
    format_page_display_name,
    format_sound_output_label,
    get_guardian_apk_path,
    load_settings,
    memc_jni_key_for_mode,
    normalize_connection_mode,
    normalize_sound_output_value,
    parse_hdmi_edid_flags,
    parse_hdmi_edid_int,
    strip_guardian_package_from_accessibility,
    update_settings,
)
from .network_scan import (
    WindowsAdapterError,
    enumerate_windows_adapter_addresses,
    is_scan_adapter,
    is_tcp_endpoint_open,
    parse_force_subnets,
)
from .presets import (
    PICTURE_PRESET_JNI_KEYS,
    PICTURE_PRESET_SETTINGS_KEYS,
    freesync_jni_key,
)
from .widgets import InstallProgressDialog, OverlayResizeFilter

CREATE_NEW_CONSOLE = getattr(subprocess, "CREATE_NEW_CONSOLE", 0x00000010)
RESUME_DISCOVERY_INTERVAL_SECONDS = 30.0


def _is_daemon_adb(adb):
    """严格判断 adb 是否处于 Hybrid Daemon 模式（兼容 mock.Mock 与简化替身）。"""
    checker = getattr(adb, "is_daemon_mode", None)
    return callable(checker) and checker() is True


def _adb_has_cleared_ip(adb):
    """判断支持 ip 属性的 ADB 客户端是否已清空连接目标。"""
    return bool(
        adb is not None
        and hasattr(adb, "ip")
        and not str(getattr(adb, "ip", "") or "").strip()
    )


def _capture_intent_snapshot(host):
    """捕获当前连接意图代数和目标 IP；若替身无 ip 属性，ip 返回 None。"""
    adb = getattr(host, "adb", None)
    has_ip = adb is not None and hasattr(adb, "ip")
    ip = str(getattr(adb, "ip", "") or "").strip() if has_ip else None
    generation = getattr(host, "_connection_intent_generation", 0)
    return generation, ip


def _is_intent_snapshot_current(host, generation, ip):
    """校验异步任务在跨线程边界后连接意图与目标 IP 是否仍然有效。"""
    if getattr(host, "_cleanup_done", False) or getattr(host, "_windows_session_ending", False):
        return False
    checker = getattr(host, "_connection_intent_is_current", None)
    if ip is not None:
        if callable(checker):
            return checker(generation, ip)
        current_ip = str(getattr(getattr(host, "adb", None), "ip", "") or "").strip()
        if not current_ip or current_ip != ip:
            return False
    return getattr(host, "_connection_intent_generation", 0) == generation


def _apply_source_media_flags(target, flags_map=None, adb=None):
    """统一解析媒体音量和静音标志；flags 缺失时再回退单次 ADB 读取。"""
    flags_map = flags_map or {}
    raw_vol = flags_map.get("volume")
    if raw_vol is None and adb is not None and hasattr(adb, "media_volume"):
        try:
            raw_vol = adb.media_volume(check=False)
        except Exception:
            raw_vol = None
    if raw_vol is not None:
        try:
            vol_int = int(raw_vol)
            if 0 <= vol_int <= 100:
                target["volume_music_speaker"] = vol_int
        except (TypeError, ValueError):
            pass

    raw_muted = flags_map.get("muted")
    if raw_muted in ("0", "1"):
        target["media_muted"] = 1 if raw_muted == "1" else 0
    elif adb is not None and hasattr(adb, "media_muted"):
        try:
            muted = adb.media_muted(check=False)
        except Exception:
            muted = None
        if muted is not None:
            target["media_muted"] = 1 if muted else 0


def _parse_mode_320_and_freesync(source, jni_map):
    """根据当前信号源和 JNI 映射提取 mode_320 与 freesync。"""
    parsed = {}
    jni_map = jni_map or {}
    if freesync_jni_key(source) == "g_video__dp_adaptive_sync":
        dp_edid = jni_map.get("g_fusion_picture__dp_edid_version")
        if dp_edid is not None:
            try:
                parsed["mode_320"] = 1 if int(str(dp_edid).strip()) == 3 else 0
            except (TypeError, ValueError):
                pass
        dp_as = jni_map.get("g_video__dp_adaptive_sync")
        if dp_as is not None:
            try:
                parsed["freesync"] = 1 if int(str(dp_as).strip()) == 1 else 0
            except (TypeError, ValueError):
                pass
        return parsed

    edid_raw = jni_map.get("g_fusion_picture__hdmi_edid_version")
    fs_raw = jni_map.get("g_video__freesync_switch")
    mode_320_val, freesync_val = parse_hdmi_edid_flags(edid_raw, fs_raw)
    edid_int = parse_hdmi_edid_int(edid_raw)
    fs_int = parse_hdmi_edid_int(fs_raw)
    if edid_int is not None:
        parsed["mode_320"] = mode_320_val
    if edid_int in HDMI_EDID_KNOWN_VALUES or fs_int is not None:
        parsed["freesync"] = freesync_val
    return parsed


def _resolve_mode_320_and_freesync_from_adb(adb, source, jni_map=None, strict_hdmi=False):
    """结合已采集 JNI 映射和按需回读解析 mode_320 / freesync。"""
    merged = dict(jni_map or {})
    if freesync_jni_key(source) == "g_video__dp_adaptive_sync":
        needed = [
            key
            for key in ("g_fusion_picture__dp_edid_version", "g_video__dp_adaptive_sync")
            if merged.get(key) is None
        ]
        if needed:
            merged.update(adb.jni_batch_get_or_single(needed) or {})
        return _parse_mode_320_and_freesync(source, merged)

    needed = [
        key
        for key in ("g_fusion_picture__hdmi_edid_version", "g_video__freesync_switch")
        if merged.get(key) is None
    ]
    if needed:
        res = (
            adb.jni_batch_get_or_single(needed, check=True)
            if strict_hdmi
            else adb.jni_batch_get_or_single(needed)
        )
        merged.update(res or {})
    return _parse_mode_320_and_freesync(source, merged)


def _assign_snapshot_setting(target, key, raw):
    """按配置键语义解析并写入快照字段。"""
    if raw in (None, "", "null", "N/A"):
        return
    if key == SOUND_OUTPUT_SETTINGS_KEY:
        sound_val = normalize_sound_output_value(raw)
        if sound_val is not None:
            target[key] = sound_val
        return
    try:
        target[key] = int(raw)
    except (TypeError, ValueError):
        target[key] = raw


def _warm_daemon_for_adb(adb, log_fn=None, reason="连接"):
    """在 Hybrid Daemon 模式下预热设备常驻服务，失败时自动回退 ADB。"""
    if not _is_daemon_adb(adb) or not callable(getattr(adb, "ensure_daemon", None)):
        return False
    if not str(getattr(adb, "ip", "") or "").strip():
        return False
    adb._daemon_retry_after = 0.0
    ready = bool(adb.ensure_daemon(check=False))
    if callable(log_fn):
        if ready:
            log_fn(f"{reason}完成：混合加速 (Daemon) 已就绪")
        else:
            log_fn(f"{reason}后 Daemon 启动未就绪，已自动回退兼容模式 (ADB)")
    return ready


def apply_picture_jni_overrides(settings_vals, jni_batch_vals):
    """把画面页的 JNI 回读值覆盖到 settings 值上，返回需单独下发的 JNI 键。

    画面页里的多项以 JNI 为准而不是 settings —— settings 会漂移（用户用显示器
    自带的 OSD 改过、或上一次写入只成功了一半），只信 settings 会让界面显示的
    值与硬件实际不符。

    背光读数要另外走 jni_values_signal 去驱动滑杆，所以单独返回，其余直接就地
    覆盖 `settings_vals`。页面刷新与预设快照采集共用本函数，保证两边口径一致。
    """
    jni_out = {}

    # 背光：JNI 是真实生效值
    if "g_disp__disp_back_light" in jni_batch_vals:
        jni_out["g_disp__disp_back_light"] = jni_batch_vals["g_disp__disp_back_light"]

    # 色域：MTK 值和 settings 值同域，直接覆盖主键和旧 OSD 键
    if "g_video__vid_gamut_mapping_mode" in jni_batch_vals:
        try:
            gamut_val = int(jni_batch_vals["g_video__vid_gamut_mapping_mode"])
            settings_vals["tv_picture_advanced_video_color_space"] = gamut_val
            settings_vals["tv_picture_video_color_space"] = gamut_val
        except (TypeError, ValueError): pass

    # 色温：Settings.Global 与 JNI 均存 MTK 枚举，按固件 PictureSettingsManagerImpl.convertColorTempToXiaoMi
    # 规则统一转成 UI 枚举（未知值兜底 0=冷色，与小米 OSD 保持一致）
    if "g_video__clr_temp" in jni_batch_vals:
        try:
            clr_val = int(jni_batch_vals["g_video__clr_temp"])
            settings_vals["picture_color_temperature"] = MTK_TO_XIAOMI_COLOR_TEMP.get(clr_val, 0)
        except (TypeError, ValueError): pass
    elif "picture_color_temperature" in settings_vals:
        try:
            clr_val = int(settings_vals["picture_color_temperature"])
            settings_vals["picture_color_temperature"] = MTK_TO_XIAOMI_COLOR_TEMP.get(clr_val, 0)
        except (TypeError, ValueError): pass

    # 精密控光：覆盖官方主键和旧 OSD 键
    if "g_video__vid_local_dimming" in jni_batch_vals:
        try:
            dim_val = int(jni_batch_vals["g_video__vid_local_dimming"])
            settings_vals["picture_local_dimming"] = dim_val
            settings_vals["tv_picture_video_local_dimming"] = dim_val
        except (TypeError, ValueError): pass

    # 光感：菜单读的是 MTK 侧
    if "g_video__light_sensor_switch" in jni_batch_vals:
        try:
            settings_vals["tv_picture_light_sensor"] = int(
                jni_batch_vals["g_video__light_sensor_switch"]
            )
        except (TypeError, ValueError): pass

    # HDR 色调映射：OSD 索引与 MTK 底层枚举不同，两个键存不同枚举
    if "g_video__vid_hdr_tone_mapping_mode" in jni_batch_vals:
        try:
            tone_val = int(jni_batch_vals["g_video__vid_hdr_tone_mapping_mode"])
            settings_vals["picture_hdr_tone_mapping"] = tone_val
            ui_val = HDR_TONE_MAPPING_MTK_TO_UI.get(tone_val)
            if ui_val is not None:
                settings_vals["settings_display_hdr_color_tone"] = ui_val
        except (TypeError, ValueError): pass

    # 运动补偿 (MEMC)：普通模式与游戏模式读不同的 MTK 键，统一覆盖逻辑主键
    memc_mode = settings_vals.get("picture_mode")
    if memc_mode in (None, "", "null", "N/A"):
        memc_mode = settings_vals.get("picture_preset_scenario")
    memc_jni_key = memc_jni_key_for_mode(memc_mode)
    if memc_jni_key in jni_batch_vals:
        try:
            settings_vals[MEMC_SETTINGS_KEY] = int(jni_batch_vals[memc_jni_key])
        except (TypeError, ValueError): pass

    return jni_out


class DeviceFeaturesMixin:
    def _source_page_is_active(self):
        stacked_widget = getattr(self, "stackedWidget", None)
        page = stacked_widget.currentWidget() if stacked_widget is not None else None
        return bool(page and page.objectName() == "sourcePage")

    def _start_source_polling(self):
        if not getattr(self, "adb_connected", False) or not self._source_page_is_active():
            return
        self._source_poll_armed = True
        self._source_poll_timer.start(2000)

    def _stop_source_polling(self):
        self._source_poll_armed = False
        timer = getattr(self, "_source_poll_timer", None)
        if timer is not None:
            timer.stop()

    def _poll_source_state(self):
        should_stop = (
            getattr(self, "_cleanup_done", False)
            or getattr(self, "_windows_session_ending", False)
            or not getattr(self, "adb_connected", False)
            or not getattr(self, "_source_poll_armed", False)
            or not self._source_page_is_active()
        )
        if should_stop:
            self._stop_source_polling()
            return
        if getattr(self, "_source_poll_checking", False) or self._adb_channel_busy():
            return
        self._source_poll_checking = True
        intent_generation, intent_ip = _capture_intent_snapshot(self)

        def do():
            try:
                if not _is_intent_snapshot_current(self, intent_generation, intent_ip):
                    return
                with self.adb.transaction():
                    if not _is_intent_snapshot_current(self, intent_generation, intent_ip):
                        return
                    raw_source = None
                    raw_sound = None
                    snap = None
                    polled = {}
                    if (
                        _is_daemon_adb(self.adb)
                        and callable(getattr(self.adb, "daemon_query", None))
                    ):
                        try:
                            snap = self.adb.daemon_query(
                                settings_keys=("mitv.tvplayer.hdmi.last.source", SOUND_OUTPUT_SETTINGS_KEY),
                                flags=("volume", "muted"),
                                check=False,
                            )
                        except Exception:
                            snap = None
                    if snap is not None and "mitv.tvplayer.hdmi.last.source" in (snap.get("settings") or {}):
                        settings_map = snap.get("settings") or {}
                        flags_map = snap.get("flags") or {}
                        raw_source = settings_map.get("mitv.tvplayer.hdmi.last.source")
                        raw_sound = settings_map.get(SOUND_OUTPUT_SETTINGS_KEY)
                        _apply_source_media_flags(polled, flags_map=flags_map, adb=None)
                    else:
                        raw_source = self.adb.get(
                            "mitv.tvplayer.hdmi.last.source",
                            check=True,
                        )
                        try:
                            raw_sound = self.adb.get(
                                SOUND_OUTPUT_SETTINGS_KEY,
                                check=False,
                            )
                        except Exception:
                            raw_sound = None
                        _apply_source_media_flags(polled, flags_map=None, adb=self.adb)
                if not _is_intent_snapshot_current(self, intent_generation, intent_ip):
                    return
                source_text = str(raw_source or "").strip()
                if adb_text_has_disconnected_marker(source_text):
                    return
                if source_text and source_text.lower() not in ("null", "n/a"):
                    try:
                        polled["mitv.tvplayer.hdmi.last.source"] = int(source_text)
                    except ValueError:
                        polled["mitv.tvplayer.hdmi.last.source"] = source_text
                sound_val = normalize_sound_output_value(raw_sound)
                if sound_val is not None:
                    polled[SOUND_OUTPUT_SETTINGS_KEY] = sound_val
                if not polled:
                    return
                if (
                    getattr(self, "_source_poll_armed", False)
                    and getattr(self, "adb_connected", False)
                    and _is_intent_snapshot_current(self, intent_generation, intent_ip)
                ):
                    self.values_signal.emit(polled)
            except Exception:
                # 尽力同步即可；临时断连由现有保活/重连机制负责。
                return
            finally:
                self._source_poll_checking = False

        async_run(do)

    def initialize_device_features(self):
        """初始化设备连接、扫描和页面加载所需的共享状态。"""
        self.adb = Adb("")
        conn_mode = normalize_connection_mode(load_settings().get("connection_mode"))
        if hasattr(self.adb, "set_connection_mode"):
            self.adb.set_connection_mode(conn_mode)
        else:
            self.adb.connection_mode = conn_mode
        emit_watch_cb = getattr(self, "_emit_daemon_watch_event", None)
        if hasattr(self.adb, "set_daemon_event_callback") and callable(emit_watch_cb):
            self.adb.set_daemon_event_callback(emit_watch_cb)
        self._pending_watch_pages = set()
        self._source_names = {
            23: "HDMI 1", 24: "HDMI 2", 29: "DP", 30: "USBC",
            "23": "HDMI 1", "24": "HDMI 2", "29": "DP", "30": "USBC",
        }
        self.source_var_text = "未知"
        self._page_loaded = set()
        self._page_loading = set()
        self._page_data_keys = {
            "picturePage": {
                "settings": [
                    "picture_mode", "picture_backlight", "xiaomi_picture_backlight",
                    "picture_preset_scenario", "power_picture_off",
                    "picture_brightness", "picture_contrast",
                    "picture_saturation", "picture_hue", "picture_sharpness",
                    "picture_color_temperature", "picture_red_gain", "picture_green_gain",
                    "picture_blue_gain", "picture_local_dimming",
                    "tv_picture_video_local_dimming", "picture_hdr_tone_mapping",
                    "settings_display_hdr_color_tone", "picture_dynamic_definition",
                    MEMC_SETTINGS_KEY,
                    "picture_response_time", "tv_picture_advanced_video_color_space",
                    "tv_picture_video_color_space", "tv_picture_light_sensor",
                ],
                "jni": [
                    "g_disp__disp_back_light", "g_video__vid_gamut_mapping_mode",
                    "g_video__clr_temp", "g_video__vid_local_dimming",
                    "g_video__vid_hdr_tone_mapping_mode", "g_video__light_sensor_switch",
                    MEMC_JNI_KEY, MEMC_GAME_JNI_KEY,
                ],
            },
            "gamePage": {
                "settings": [
                    "picture_mode", "picture_preset_scenario", "power_picture_off",
                    "front_sight_index", "mt_game_dynamic_ft", "mt_game_scope",
                    "mt_game_scope_night", "monitor_menu_fps_counter",
                    "monitor_menu_stopwatch", "monitor_menu_timer",
                    "mitv.tvplayer.hdmi.last.source",
                ],
                "jni_mode": True,
            },
            "sourcePage": {"settings": ["mitv.tvplayer.hdmi.last.source", SOUND_OUTPUT_SETTINGS_KEY]},
            "lightPage": {
                "settings": [
                    "atmosphere_light_switcher_pm2", "atmosphere_light_illumination",
                    "atmosphere_light_color_temp", "atmosphere_light_color_value",
                ],
            },
        }
        self.adb_connected = False
        self._scan_id = 0
        self._scan_running = False
        self._scan_cancel_event = None
        self._connection_in_progress = False
        self._adb_busy_until = 0.0
        self._adb_keepalive_checking = False
        self._adb_server_ever_alive = False
        self._adb_server_monitor_checking = False
        self._adb_server_down_notified = False
        self._adb_server_failure_notified = False
        self._adb_server_retry_after = 0.0
        self._connection_intent_generation = 0
        self._resume_reconnect_generation = 0
        self._resume_reconnect_attempt = 0
        self._resume_reconnect_active = False
        self._resume_reconnect_checking = False
        self._resume_waiting_for_network = False
        self._resume_network_signature = None
        self._resume_target_probe_checking = False
        self._resume_target_available = None
        self._resume_discovery_checking = False
        self._resume_discovery_cancel_event = None
        self._resume_discovery_exhausted = False
        self._connected_on_current_network = False
        self._resume_next_discovery_at = 0.0
        self._resume_manual_selection_required = False
        self._last_windows_resume_at = None
        timer_parent = self if isinstance(self, QObject) else None
        self._source_poll_armed = False
        self._source_poll_checking = False
        self._source_poll_timer = QTimer(timer_parent)
        self._source_poll_timer.setInterval(2000)
        self._source_poll_timer.timeout.connect(
            lambda: DeviceFeaturesMixin._poll_source_state(self)
        )
        self._resume_retry_timer = QTimer(timer_parent)
        self._resume_retry_timer.setSingleShot(True)
        self._resume_retry_timer.setInterval(3000)
        self._resume_retry_timer.timeout.connect(
            lambda: DeviceFeaturesMixin._run_resume_reconnect_attempt(self)
        )
        self._resume_network_timer = QTimer(timer_parent)
        self._resume_network_timer.setInterval(2000)
        self._resume_network_timer.timeout.connect(
            lambda: DeviceFeaturesMixin._check_resume_network_change(self)
        )

    def _invalidate_connection_intent(self):
        self._connection_intent_generation = (
            getattr(self, "_connection_intent_generation", 0) + 1
        )
        return self._connection_intent_generation

    def _connection_intent_is_current(self, generation, ip):
        return (
            generation == getattr(self, "_connection_intent_generation", 0)
            and str(getattr(self.adb, "ip", "") or "").strip() == ip
            and not getattr(self, "_cleanup_done", False)
            and not getattr(self, "_windows_session_ending", False)
        )

    def _network_signature(self):
        try:
            records = enumerate_windows_adapter_addresses()
        except WindowsAdapterError:
            return None
        except Exception as exc:
            self.log(f"读取 Windows 网卡状态失败: {exc}")
            return None
        # 与扫描同一口径：包含 Hyper-V 虚拟交换机网卡和设置里的强制网卡/网段，
        # 否则外部交换机场景下"网络变化检测"会以为一直没有网络
        settings = load_settings()
        force_devices = settings.get("scan_force_devices") or ()
        block_devices = settings.get("scan_block_devices") or ()
        force_subnets = parse_force_subnets(settings.get("scan_force_subnets") or ())
        signature = [
            (
                record.interface_index,
                record.interface_name,
                str(record.local_ip),
                record.prefix_length,
                record.metric,
                record.if_type,
                record.oper_status,
                record.media_connected,
            )
            for record in records
            if is_scan_adapter(record, force_devices, force_subnets, block_devices)
        ]
        return tuple(sorted(signature))

    def _handle_windows_resume(self):
        now = time.monotonic()
        last_resume = getattr(self, "_last_windows_resume_at", None)
        if last_resume is not None and now - last_resume < 2.0:
            return
        self._last_windows_resume_at = now
        self._start_resume_reconnect("Windows 唤醒")

    def _handle_connection_recovery_request(self, generation, ip, reason):
        if not self._connection_intent_is_current(generation, ip):
            return
        self._start_resume_reconnect(reason)

    def _resume_flow_active(self):
        return bool(
            getattr(self, "_resume_reconnect_active", False)
            or getattr(self, "_resume_waiting_for_network", False)
            or getattr(self, "_resume_discovery_checking", False)
            or getattr(self, "_resume_manual_selection_required", False)
        )

    def _start_resume_reconnect(self, reason):
        if getattr(self, "_cleanup_done", False) or getattr(self, "_windows_session_ending", False):
            return
        if getattr(self, "_connection_in_progress", False) or getattr(self, "_scan_running", False):
            self.log(f"{reason}: 手动连接或扫描进行中，跳过自动重连")
            return
        ip = str(getattr(self.adb, "ip", "") or "").strip()
        if not ip:
            return
        if getattr(self, "_resume_reconnect_active", False):
            self.log(f"{reason}: 重连已在进行中")
            return

        discovery_cancel = getattr(self, "_resume_discovery_cancel_event", None)
        if discovery_cancel is not None:
            discovery_cancel.set()

        self._resume_reconnect_generation += 1
        self._resume_reconnect_attempt = 0
        self._resume_reconnect_active = True
        self._resume_reconnect_checking = False
        self._resume_waiting_for_network = False
        self._resume_network_signature = None
        self._resume_target_probe_checking = False
        self._resume_discovery_checking = False
        self._resume_discovery_cancel_event = None
        self._resume_retry_timer.stop()
        self._resume_network_timer.stop()
        self.log(f"{reason}: 开始检查并恢复显示器连接")
        self._run_resume_reconnect_attempt()

    def _run_resume_reconnect_attempt(self):
        if not getattr(self, "_resume_reconnect_active", False):
            return
        if getattr(self, "_cleanup_done", False) or getattr(self, "_windows_session_ending", False):
            self._cancel_resume_reconnect()
            return
        if getattr(self, "_resume_reconnect_checking", False):
            return
        ip = str(getattr(self.adb, "ip", "") or "").strip()
        if not ip:
            self._cancel_resume_reconnect()
            return

        self._resume_reconnect_attempt += 1
        attempt = self._resume_reconnect_attempt
        generation = self._resume_reconnect_generation
        intent_generation = getattr(self, "_connection_intent_generation", 0)
        self._resume_reconnect_checking = True
        self.status_signal.emit(f"连接中...（唤醒后重连，第 {attempt}/5 次）")

        def do():
            ok = False
            detail = "unknown"
            try:
                with self.adb.transaction():
                    if not self._connection_intent_is_current(intent_generation, ip):
                        detail = "连接请求已取消"
                        return
                    serial = format_adb_serial(ip)
                    state = adb_device_state(serial, timeout=3)
                    if state != "device":
                        if not self._connection_intent_is_current(intent_generation, ip):
                            detail = "连接请求已取消"
                            return
                        _ok_reconnected, state = self.adb.reconnect()
                    if state == "device":
                        if not self._connection_intent_is_current(intent_generation, ip):
                            detail = "连接请求已取消"
                            return
                        model = adb_run(
                            ["-s", serial, "shell", "getprop ro.product.model"],
                            timeout=3,
                        ).strip()
                        if adb_text_has_disconnected_marker(model):
                            detail = model
                        else:
                            ok = True
                            detail = model or ip
                    else:
                        detail = state
            except Exception as exc:
                detail = str(exc) or "unknown"
            finally:
                self.resume_reconnect_finished.emit(generation, attempt, ok, detail)

        async_run(do)

    def _warm_daemon_async(self, reason="切换"):
        """异步预热常驻 Daemon（供主线程回调后调用）。"""
        if not _is_daemon_adb(self.adb):
            return
        ip = str(getattr(self.adb, "ip", "") or "").strip()
        if not ip:
            return
        intent_generation = getattr(self, "_connection_intent_generation", 0)

        def do():
            if not self._connection_intent_is_current(intent_generation, ip):
                return
            _warm_daemon_for_adb(self.adb, getattr(self, "log", None), reason=reason)

        async_run(do)

    def set_connection_mode(self, mode):
        """切换并持久化连接模式（兼容模式 ADB / 混合加速 Daemon）。"""
        normalized = normalize_connection_mode(mode)
        update_settings({"connection_mode": normalized})
        if hasattr(self.adb, "set_connection_mode"):
            self.adb.set_connection_mode(normalized)
        else:
            self.adb.connection_mode = normalized
        if hasattr(self, "_update_connection_mode_button"):
            self._update_connection_mode_button(normalized)
        self.log(f"连接模式已切换为: {format_connection_mode_label(normalized)}")
        if normalized == CONNECTION_MODE_DAEMON and getattr(self, "adb_connected", False):
            self._warm_daemon_async(reason="模式切换")
        elif normalized != CONNECTION_MODE_DAEMON:
            stop_watch = getattr(self.adb, "stop_daemon_watch", None)
            if callable(stop_watch):
                stop_watch()

    def _finish_resume_reconnect_attempt(self, generation, attempt, ok, detail):
        if generation != getattr(self, "_resume_reconnect_generation", -1):
            return
        self._resume_reconnect_checking = False
        if ok:
            self._resume_reconnect_active = False
            self._resume_waiting_for_network = False
            self._resume_target_available = None
            self._resume_discovery_exhausted = False
            self._connected_on_current_network = True
            self._resume_manual_selection_required = False
            self._resume_retry_timer.stop()
            self._resume_network_timer.stop()
            unignore_scan_ip(getattr(self.adb, "ip", ""))
            self.status_signal.emit(f"已连接: {detail}")
            self.log(f"唤醒后连接已恢复: {detail}")
            if hasattr(self, "_warm_daemon_async"):
                self._warm_daemon_async(reason="唤醒重连")
            return

        if attempt < 5:
            self.log(f"唤醒后第 {attempt}/5 次重连失败: {detail}，3 秒后重试")
            self._resume_retry_timer.start(3000)
            return

        self._resume_reconnect_active = False
        self._resume_waiting_for_network = True
        self._resume_network_signature = self._network_signature()
        self.status_signal.emit("未连接（重连 5 次失败，等待显示器或网络恢复）")
        self._resume_network_timer.start(2000)
        if getattr(self, "_connected_on_current_network", False) or getattr(
            self, "_resume_discovery_exhausted", False
        ):
            self.log("重连 5 次仍失败，持续监听原地址端口等待显示器唤醒")
            return
        self.log("重连 5 次仍失败，等待显示器 ADB 端口或 Windows 网络恢复")
        self._start_resume_discovery()

    def _start_resume_discovery(self):
        if not getattr(self, "_resume_waiting_for_network", False):
            return
        if getattr(self, "_resume_discovery_exhausted", False):
            return
        if getattr(self, "_resume_discovery_checking", False):
            return
        if getattr(self, "_resume_manual_selection_required", False):
            return
        if getattr(self, "_scan_running", False):
            self._resume_next_discovery_at = (
                time.monotonic() + RESUME_DISCOVERY_INTERVAL_SECONDS
            )
            return
        if getattr(self, "_connection_in_progress", False):
            return
        if getattr(self, "_cleanup_done", False) or getattr(self, "_windows_session_ending", False):
            return
        next_discovery_at = getattr(self, "_resume_next_discovery_at", 0.0)
        if next_discovery_at > 0 and time.monotonic() < next_discovery_at:
            return

        generation = self._resume_reconnect_generation
        cancel_event = threading.Event()
        self._resume_discovery_checking = True
        self._resume_discovery_cancel_event = cancel_event
        self.log("旧 IP 重连失败，扫描物理局域网查找显示器的新地址")

        def do():
            devices = []
            detail = ""
            try:
                devices = scan_adb(log=self.log, cancel_event=cancel_event)
            except Exception as exc:
                detail = str(exc) or "扫描异常"
            finally:
                self.resume_discovery_finished.emit(generation, devices, detail)

        async_run(do)

    def _finish_resume_discovery(self, generation, devices, detail):
        if generation != getattr(self, "_resume_reconnect_generation", -1):
            return
        self._resume_discovery_checking = False
        self._resume_discovery_cancel_event = None
        if not getattr(self, "_resume_waiting_for_network", False):
            return
        if getattr(self, "_resume_manual_selection_required", False):
            return
        # 每轮网络周期只做一次后台全网段扫描，避免持续弹出无线调试授权弹窗
        self._resume_discovery_exhausted = True
        self._resume_next_discovery_at = 0.0
        if detail:
            self.log(f"显示器地址扫描失败: {detail}")
            return

        mitv_devices = [
            (str(ip), model)
            for ip, model in devices
            if is_mitv_model(model)
        ]
        if len(mitv_devices) > 1:
            self._resume_manual_selection_required = True
            self._resume_next_discovery_at = 0.0
            self.devices_signal.emit(
                getattr(self, "_scan_id", 0),
                mitv_devices,
            )
            message = f"局域网发现 {len(mitv_devices)} 台显示器，请手动选择"
            self.status_signal.emit(message)
            self.log(message)
            return
        if not mitv_devices:
            return

        new_ip, model = mitv_devices[0]
        old_ip = str(getattr(self.adb, "ip", "") or "").strip()
        if new_ip != old_ip:
            self._invalidate_connection_intent()
            self.adb.ip = new_ip
            self.ip_entry.setText(new_ip)
            update_settings({"saved_ip": new_ip})
            self.log(f"发现显示器地址已变化: {old_ip} -> {new_ip}")
        else:
            self.log(f"局域网扫描重新发现显示器: {model} ({new_ip})")
        self._start_resume_reconnect("局域网发现显示器")

    def _check_resume_network_change(self):
        if not getattr(self, "_resume_waiting_for_network", False):
            return
        if getattr(self, "_cleanup_done", False) or getattr(self, "_windows_session_ending", False):
            self._cancel_resume_reconnect()
            return
        if not str(getattr(self.adb, "ip", "") or "").strip():
            self._cancel_resume_reconnect()
            return
        if getattr(self, "_scan_running", False):
            return

        signature = self._network_signature()
        if signature is not None:
            if self._resume_network_signature is None:
                self._resume_network_signature = signature
            elif signature != self._resume_network_signature:
                self.log("检测到 Windows 网络状态变化，重新尝试连接显示器")
                self._connected_on_current_network = False
                self._resume_discovery_exhausted = False
                self._resume_next_discovery_at = 0.0
                clear_ignored_scan_ips()
                self._start_resume_reconnect("网络状态变化")
                return

        if getattr(self, "_resume_discovery_checking", False):
            return
        if getattr(self, "_resume_target_probe_checking", False):
            return
        next_discovery_at = getattr(self, "_resume_next_discovery_at", 0.0)
        if next_discovery_at > 0 and time.monotonic() >= next_discovery_at:
            self._start_resume_discovery()
            return
        generation = self._resume_reconnect_generation
        ip = str(getattr(self.adb, "ip", "") or "").strip()
        self._resume_target_probe_checking = True

        def do():
            available = is_tcp_endpoint_open(ip, 5555, timeout=0.5)
            self.reconnect_target_probe_finished.emit(generation, available)

        async_run(do)

    def _finish_reconnect_target_probe(self, generation, available):
        if generation != getattr(self, "_resume_reconnect_generation", -1):
            return
        self._resume_target_probe_checking = False
        if not getattr(self, "_resume_waiting_for_network", False):
            return
        previous = getattr(self, "_resume_target_available", None)
        self._resume_target_available = bool(available)
        if not available or previous is True:
            return
        self.log("检测到显示器 ADB 端口恢复，重新尝试连接")
        self._start_resume_reconnect("显示器已唤醒")

    def _cancel_resume_reconnect(self):
        discovery_cancel = getattr(self, "_resume_discovery_cancel_event", None)
        if discovery_cancel is not None:
            discovery_cancel.set()
        self._resume_reconnect_generation = getattr(self, "_resume_reconnect_generation", 0) + 1
        self._resume_reconnect_active = False
        self._resume_reconnect_checking = False
        self._resume_waiting_for_network = False
        self._resume_network_signature = None
        self._resume_target_probe_checking = False
        self._resume_target_available = None
        self._resume_discovery_checking = False
        self._resume_discovery_cancel_event = None
        self._resume_discovery_exhausted = False
        self._resume_next_discovery_at = 0.0
        self._resume_manual_selection_required = False
        retry_timer = getattr(self, "_resume_retry_timer", None)
        if retry_timer is not None:
            retry_timer.stop()
        network_timer = getattr(self, "_resume_network_timer", None)
        if network_timer is not None:
            network_timer.stop()

    def _monitor_adb_server(self):
        if getattr(self, "_cleanup_done", False) or getattr(self, "_windows_session_ending", False):
            return
        if getattr(self, "_connection_in_progress", False) or getattr(self, "_scan_running", False):
            return
        if DeviceFeaturesMixin._resume_flow_active(self):
            return
        if not self.adb.ip:
            return
        if self._adb_server_monitor_checking or time.monotonic() < self._adb_server_retry_after:
            return

        self._adb_server_monitor_checking = True
        ip = self.adb.ip
        intent_generation = getattr(self, "_connection_intent_generation", 0)
        was_alive = bool(
            getattr(self, "_adb_server_ever_alive", False)
            or getattr(self, "adb_connected", False)
        )

        def do():
            if is_adb_server_alive():
                self._adb_server_ever_alive = True
                self.adb_server_event.emit("healthy", "")
                return

            if was_alive:
                self.adb_server_event.emit("restarting", "")
            try:
                with self.adb.transaction():
                    if not self._connection_intent_is_current(intent_generation, ip):
                        self.adb_server_event.emit("cancelled", "")
                        return
                    if not ensure_adb_server():
                        raise RuntimeError("ADB Server 启动后未监听端口")
                    self._adb_server_ever_alive = True
                    if not self._connection_intent_is_current(intent_generation, ip):
                        self.adb_server_event.emit("cancelled", "")
                        return
                    reconnect_result = adb_run(
                        ["connect", format_adb_serial(ip)], timeout=5
                    )
                    if not str(reconnect_result or "").strip() or adb_text_has_disconnected_marker(reconnect_result):
                        raise RuntimeError(str(reconnect_result or "").strip() or "ADB 连接恢复失败")
                if was_alive:
                    self.adb_server_event.emit("recovered", reconnect_result)
                else:
                    self.adb_server_event.emit("healthy", "")
            except Exception as e:
                if was_alive:
                    self.adb_server_event.emit("failed", str(e))
                else:
                    self.adb_server_event.emit("cancelled", "")

        async_run(do)

    def _on_adb_server_event(self, event, detail):
        if getattr(self, "_cleanup_done", False):
            return

        if event in ("healthy", "cancelled"):
            self._adb_server_monitor_checking = False
            if event == "cancelled":
                return
            self._adb_server_down_notified = False
            self._adb_server_failure_notified = False
            self._adb_server_retry_after = 0.0
            return

        if event == "restarting":
            adb_obj = getattr(self, "adb", None)
            if hasattr(adb_obj, "_reset_daemon_state"):
                adb_obj._reset_daemon_state()
            if not self._adb_server_down_notified:
                self._adb_server_down_notified = True
                message = "检测到 ADB 进程被杀死，正在重启"
                self.log(message)
                if getattr(self, "osd", None):
                    self.osd.show_hud("ADB 进程", "正在重启")
                if getattr(self, "tray_icon", None):
                    self.tray_icon.showMessage(
                        "ADB 进程监控",
                        message,
                        QSystemTrayIcon.MessageIcon.Warning,
                        3500,
                    )
            return

        self._adb_server_monitor_checking = False
        if event == "recovered":
            adb_obj = getattr(self, "adb", None)
            if hasattr(adb_obj, "_reset_daemon_state"):
                adb_obj._reset_daemon_state()
            self._adb_server_retry_after = 0.0
            self._adb_server_failure_notified = False
            self._adb_server_down_notified = False
            self.log("ADB 进程已重新启动，并已尝试恢复显示器连接")
            if getattr(self, "tray_icon", None):
                self.tray_icon.showMessage(
                    "ADB 进程监控",
                    "ADB 进程已重新启动",
                    QSystemTrayIcon.MessageIcon.Information,
                    2500,
                )
            return

        if event == "failed":
            self._adb_server_retry_after = time.monotonic() + 3.0
            self.log(f"ADB 进程重启失败，将继续重试: {detail}")
            if not self._adb_server_failure_notified:
                self._adb_server_failure_notified = True
                if getattr(self, "tray_icon", None):
                    self.tray_icon.showMessage(
                        "ADB 进程监控",
                        "ADB 进程重启失败，正在持续重试",
                        QSystemTrayIcon.MessageIcon.Critical,
                        4000,
                    )

    def _keep_adb_alive(self):
        if getattr(self, "_cleanup_done", False) or getattr(self, "_windows_session_ending", False):
            return
        if getattr(self, "_connection_in_progress", False) or getattr(self, "_scan_running", False):
            return
        if DeviceFeaturesMixin._resume_flow_active(self):
            return
        if not self.adb.ip:
            return
        if getattr(self, "_adb_keepalive_checking", False):
            return
        if time.monotonic() < getattr(self, "_adb_busy_until", 0.0):
            return
        self._adb_keepalive_checking = True
        ip = self.adb.ip
        intent_generation = getattr(self, "_connection_intent_generation", 0)

        def do():
            try:
                with self.adb.transaction():
                    if not self._connection_intent_is_current(intent_generation, ip):
                        return
                    if DeviceFeaturesMixin._resume_flow_active(self):
                        return
                    serial = format_adb_serial(ip)
                    state = adb_device_state(serial, timeout=3)
                    if state == "device":
                        return
                    if not self._connection_intent_is_current(intent_generation, ip):
                        return

                    # 先 disconnect 清除可能存在的 stale transport，
                    # 否则 adb connect 会返回 "already connected" 但实际 TCP 已断
                    self.status_signal.emit(f"连接中...（{adb_device_state_label(state)}，正在重连）")
                    state = self.adb.reconnect()[1]
                    if not self._connection_intent_is_current(intent_generation, ip):
                        return
                    if state != "device":
                        self.status_signal.emit(disconnected_status_text(state))
                        self.connection_recovery_requested.emit(
                            intent_generation,
                            ip,
                            "显示器休眠或临时断连",
                        )
                        return

                    m = adb_run(["-s", serial, "shell", "getprop ro.product.model"], timeout=3).strip()
                    if not self._connection_intent_is_current(intent_generation, ip):
                        return
                    if adb_text_has_disconnected_marker(m):
                        self.status_signal.emit(disconnected_status_text(m))
                        self.connection_recovery_requested.emit(
                            intent_generation,
                            ip,
                            "显示器休眠或临时断连",
                        )
                        return
                    if _is_daemon_adb(self.adb):
                        if getattr(self.adb, "_daemon_ready", True) is False:
                            _warm_daemon_for_adb(self.adb, getattr(self, "log", None), reason="保活")
                            if not self._connection_intent_is_current(intent_generation, ip):
                                return
                        else:
                            start_watch = getattr(self.adb, "start_daemon_watch", None)
                            if callable(start_watch):
                                start_watch()
                    cancel_resume = getattr(self, "_cancel_resume_reconnect", None)
                    if callable(cancel_resume):
                        cancel_resume()
                    self.status_signal.emit(f"已连接: {m or ip}")
            finally:
                self._adb_keepalive_checking = False

        async_run(do)

    def check_connection(self):
        if not getattr(self, "adb_connected", False):
            self.message_signal.emit("warn", "未连接显示器", "当前未连接到显示器，无法完成此操作！请先在主页建立连接。")
            return False
        return True

    def _run_adb_action(self, label, operation, on_success=None, on_failure=None):
        if getattr(self, "_cleanup_done", False):
            return
        ip = str(getattr(self.adb, "ip", "") or "").strip()
        intent_generation = getattr(self, "_connection_intent_generation", 0)
        context = {
            "label": label,
            "on_success": on_success,
            "on_failure": on_failure,
        }

        def do():
            def finish_cancelled():
                context["cancelled"] = True
                self.adb_action_finished.emit(context, False, "")

            try:
                with self.adb.transaction():
                    if not self._connection_intent_is_current(intent_generation, ip):
                        finish_cancelled()
                        return
                    if getattr(self, "adb_connected", False) and ip:
                        ok, state = self.adb.ensure_connected()
                        if not self._connection_intent_is_current(intent_generation, ip):
                            finish_cancelled()
                            return
                        if not ok:
                            self.status_signal.emit(disconnected_status_text(state))
                            raise RuntimeError(f"ADB 连接已断开（{adb_device_state_label(state)}）")
                    operation()
                    if not self._connection_intent_is_current(intent_generation, ip):
                        finish_cancelled()
                        return
                    self.adb_action_finished.emit(context, True, "")
            except Exception as e:
                self.adb_action_finished.emit(context, False, str(e))

        async_run(do)

    def _finish_adb_action(self, context, ok, detail):
        if getattr(self, "_cleanup_done", False):
            return
        callback = context.get("on_success") if ok else context.get("on_failure")
        if callable(callback):
            callback()
        if ok or context.get("cancelled"):
            return
        label = context.get("label", "ADB 操作")
        message = f"{label}失败：{detail or '未知错误'}"
        self.log(message)
        if getattr(self, "osd", None):
            self.osd.show_hud(label, "失败")
        if getattr(self, "tray_icon", None):
            self.tray_icon.showMessage(
                "红米 G Pro 27U Toolbox",
                message,
                QSystemTrayIcon.MessageIcon.Warning,
                3000,
            )

    def disconnect_adb(self):
        was_resuming = bool(
            getattr(self, "_resume_reconnect_active", False)
            or getattr(self, "_resume_waiting_for_network", False)
            or getattr(self, "_resume_discovery_checking", False)
        )
        intent_generation = self._invalidate_connection_intent()
        self._cancel_resume_reconnect()
        self._connected_on_current_network = False
        self._stop_source_polling()
        was_connected = bool(getattr(self, "adb_connected", False))
        was_connecting = bool(getattr(self, "_connection_in_progress", False))
        self._connection_in_progress = False
        self._connect_generation = intent_generation
        if hasattr(self.adb, "_reset_daemon_state"):
            self.adb._reset_daemon_state()
        ip = str(getattr(self.adb, "ip", "") or "").strip()
        # 联动事务可能在等待硬件回读。先发布断连意图，避免主线程等锁。
        deferred = bool(ip and getattr(getattr(self, '_program320_controller', None), 'busy', False))
        if not deferred:
            self.adb.ip = ""
        status_signal = getattr(self, "status_signal", None)
        if (
            status_signal is not None
            and not getattr(self, "_scan_running", False)
            and (ip or was_connected or was_connecting or was_resuming)
        ):
            status_signal.emit("未连接")
        if ip:
            self.log(f"正在断开与 {ip} 的连接...")

            def do():
                if deferred:
                    with self.adb.transaction():
                        if getattr(self, '_connection_intent_generation', 0) != intent_generation:
                            return
                        self.adb.ip = ''
                if getattr(self, "_connection_intent_generation", 0) != intent_generation:
                    return
                adb_run(["disconnect", format_adb_serial(ip)])
                if getattr(self, "_connection_intent_generation", 0) != intent_generation:
                    return
                self.log("连接已断开")

            async_run(do)
        elif was_connected or was_connecting or was_resuming:
            self.log("连接已断开")

    def _auto_connect_on_startup(self):
        # 和其它周期定时器一样先看清理标记：它由 QTimer.singleShot(900) 排程，
        # 程序退出（或测试里窗口已销毁）后还会被事件循环翻出来，那时再去连设备
        # 或扫内网就晚了 —— 会留下一串指向已销毁对象的 adb 进程。
        if getattr(self, "_cleanup_done", False) or getattr(self, "_windows_session_ending", False):
            return
        if getattr(self, "adb_connected", False):
            return
        if getattr(self, "_connection_in_progress", False) or getattr(self, "_scan_running", False):
            return

        saved_ip = load_settings().get("saved_ip", "").strip()
        if not saved_ip:
            self.log("启动自动连接: 未找到上次设备，开始扫描内网")
            self.auto_scan_signal.emit()
            return

        self.ip_entry.setText(saved_ip)
        intent_generation = self._invalidate_connection_intent()
        self._cancel_resume_reconnect()
        self._connect_generation = intent_generation
        self._connection_in_progress = True
        self.adb.ip = saved_ip
        self.status_signal.emit("连接中...")
        self.log(f"启动自动连接: 尝试连接上次设备 {saved_ip}")

        def do():
            try:
                with self.adb.transaction():
                    if not self._connection_intent_is_current(intent_generation, saved_ip):
                        return
                    if ensure_adb_server():
                        self._adb_server_ever_alive = True
                    ok = self.adb.connect()
                    if not self._connection_intent_is_current(intent_generation, saved_ip):
                        return
                    if ok:
                        self._adb_server_ever_alive = True
                        self.adb.check_and_heal_jar()
                        if not self._connection_intent_is_current(intent_generation, saved_ip):
                            return
                        m = self.adb.get_model().strip()
                        if not self._connection_intent_is_current(intent_generation, saved_ip):
                            return
                        if adb_text_has_disconnected_marker(m):
                            self.adb.ip = ""
                            self.status_signal.emit(disconnected_status_text(m))
                            self.log(f"启动自动连接后设备状态异常: {m}")
                            return
                        unignore_scan_ip(saved_ip)
                        self._connected_on_current_network = True
                        self._resume_target_available = None
                        self._resume_discovery_exhausted = False
                        _warm_daemon_for_adb(self.adb, getattr(self, "log", None), reason="自动连接")
                        if not self._connection_intent_is_current(intent_generation, saved_ip):
                            return
                        self.log(f"启动自动连接成功: {saved_ip}")
                        self.status_signal.emit(f"已连接: {m or saved_ip}")
                    else:
                        self.adb.ip = ""
                        self.log(f"启动自动连接失败: {saved_ip}，开始扫描内网")
                        self.status_signal.emit("未连接")
                        self.auto_scan_signal.emit()
            except Exception as exc:
                if self._connection_intent_is_current(intent_generation, saved_ip):
                    self.adb.ip = ""
                    self.log(f"启动自动连接异常: {exc}")
                    self.status_signal.emit("未连接")
                    self.auto_scan_signal.emit()
            finally:
                if getattr(self, "_connect_generation", intent_generation) == intent_generation:
                    self._connection_in_progress = False

        async_run(do)

    def connect(self):
        if getattr(self, "_connection_in_progress", False):
            self.log("设备连接已在进行中，忽略重复请求")
            return
        ip = self.ip_entry.text().strip()
        if not ip:
            return
        intent_generation = self._invalidate_connection_intent()
        self._cancel_resume_reconnect()
        self._cancel_scan("手动连接")
        self._connect_generation = intent_generation
        self._connection_in_progress = True
        self.adb.ip = ip
        self.status_signal.emit("连接中...")
        def do():
            try:
                with self.adb.transaction():
                    if not self._connection_intent_is_current(intent_generation, ip):
                        return
                    if ensure_adb_server():
                        self._adb_server_ever_alive = True
                    ok = self.adb.connect()
                    if not self._connection_intent_is_current(intent_generation, ip):
                        return
                    if ok:
                        self._adb_server_ever_alive = True
                        update_settings({"saved_ip": ip})
                        self.adb.check_and_heal_jar()
                        if not self._connection_intent_is_current(intent_generation, ip):
                            return
                        m = self.adb.get_model().strip()
                        if not self._connection_intent_is_current(intent_generation, ip):
                            return
                        if adb_text_has_disconnected_marker(m):
                            self.adb.ip = ""
                            self.status_signal.emit(disconnected_status_text(m))
                            self.log(f"连接后设备状态异常: {m}")
                            return
                        unignore_scan_ip(ip)
                        self._connected_on_current_network = True
                        self._resume_target_available = None
                        self._resume_discovery_exhausted = False
                        _warm_daemon_for_adb(self.adb, getattr(self, "log", None), reason="手动连接")
                        if not self._connection_intent_is_current(intent_generation, ip):
                            return
                        self.log(f"连接成功: {ip}")
                        self.status_signal.emit(f"已连接: {m or ip}")
                    else:
                        self.adb.ip = ""
                        self.status_signal.emit("连接失败")
                        self.message_signal.emit("error", "错误", "连接显示器失败，请检查IP和网络连接！")
                        self.log("连接失败")
            except Exception as exc:
                if self._connection_intent_is_current(intent_generation, ip):
                    self.adb.ip = ""
                    self.status_signal.emit("连接失败")
                    self.message_signal.emit("error", "错误", f"连接显示器异常: {exc}")
                    self.log(f"连接异常: {exc}")
            finally:
                if getattr(self, "_connect_generation", intent_generation) == intent_generation:
                    self._connection_in_progress = False
        async_run(do)

    def _cancel_scan(self, reason):
        if not getattr(self, "_scan_running", False):
            return False
        event = getattr(self, "_scan_cancel_event", None)
        if event is not None:
            event.set()
        self._scan_id = getattr(self, "_scan_id", 0) + 1
        self._scan_running = False
        self._scan_cancel_event = None
        button = getattr(self, "scan_btn", None)
        if button is not None:
            button.setEnabled(True)
        self.log(f"取消内网扫描: {reason}")
        return True

    def scan_net(self, auto=False):
        if getattr(self, "adb_connected", False):
            self.log("已连接显示器，跳过自动扫描" if auto else "已连接显示器，如需重新扫描请先断开连接")
            return
        if getattr(self, "_connection_in_progress", False):
            self.log("设备正在连接，跳过内网扫描")
            return
        if getattr(self, "_resume_discovery_checking", False):
            self.log("显示器地址扫描已在进行中，忽略重复请求")
            return
        if getattr(self, "_resume_target_probe_checking", False):
            self.log("旧 IP 状态探测正在进行，忽略内网扫描")
            return
        if getattr(self, "_scan_running", False):
            self.log("内网扫描已在进行中，忽略重复请求")
            return

        auto = bool(auto)
        if not auto:
            clear_ignored_scan_ips()

        self._scan_id = getattr(self, "_scan_id", 0) + 1
        scan_id = self._scan_id
        cancel_event = threading.Event()
        self._scan_cancel_event = cancel_event
        self._scan_running = True
        self.scan_btn.setEnabled(False)
        self.status_signal.emit("扫描中...")
        self.dev_combo.clear()
        self.log("启动自动扫描物理局域网" if auto else "扫描全部物理局域网")

        found_devices = []
        def do():
            outcome = "completed"
            detail = ""
            def cb(ip, model):
                if cancel_event.is_set():
                    return
                found_devices.append((ip, model))
                self.devices_signal.emit(scan_id, list(found_devices))

            try:
                scan_adb(cb=cb, log=self.log, cancel_event=cancel_event)
                if cancel_event.is_set():
                    outcome = "cancelled"
            except WindowsAdapterError as exc:
                outcome = "failed"
                detail = str(exc)
            except Exception as exc:
                outcome = "failed"
                detail = f"扫描异常: {exc}"
                self.log(detail)
            self.scan_finished_signal.emit(
                scan_id, outcome, list(found_devices), detail
            )
        async_run(do)

    def _finish_scan(self, scan_id, outcome, dev_list, detail):
        if scan_id != getattr(self, "_scan_id", -1):
            return
        self._scan_running = False
        self._scan_cancel_event = None
        button = getattr(self, "scan_btn", None)
        if button is not None:
            button.setEnabled(True)

        if outcome == "cancelled":
            self.log("内网扫描已取消")
            return
        if outcome == "failed":
            message = detail or "未知错误"
            self.log(f"内网扫描失败: {message}")
            self.status_signal.emit(f"扫描失败: {message}")
            return

        self._update_scanned_devices(scan_id, dev_list)
        self.status_signal.emit(f"扫描完成: {len(dev_list)}台")
        if getattr(self, "adb_connected", False):
            return
        mitv_indexes = [
            index
            for index, (_ip, model) in enumerate(dev_list)
            if is_mitv_model(model)
        ]
        if len(mitv_indexes) == 1:
            self._on_dev_sel(mitv_indexes[0])
        elif len(mitv_indexes) > 1:
            if getattr(self, "_resume_waiting_for_network", False):
                self._resume_manual_selection_required = True
                self._resume_next_discovery_at = 0.0
            self.log(f"扫描发现 {len(mitv_indexes)} 台显示器，请手动选择")

    def _update_scanned_devices(self, scan_id, dev_list):
        if scan_id != getattr(self, "_scan_id", -1):
            return
        # Temporarily block signals during combobox population to prevent autoconnect loop
        self.dev_combo.blockSignals(True)
        self.dev_combo.clear()
        for ip, model in dev_list:
            self.dev_combo.addItem(f"{model} ({ip})")
        preferred_index = 0
        mitv_count = 0
        for i, (_ip, model) in enumerate(dev_list):
            if is_mitv_model(model):
                mitv_count += 1
                if mitv_count == 1:
                    preferred_index = i
        if mitv_count > 1:
            self.dev_combo.setCurrentIndex(-1)
        elif dev_list:
            self.dev_combo.setCurrentIndex(preferred_index)
        self.dev_combo.blockSignals(False)

    def _on_dev_sel(self, index):
        if index < 0:
            return
        v = self.dev_combo.itemText(index)
        if "(" in v:
            ip = v.split("(")[1].rstrip(")")
            self.ip_entry.setText(ip)
            self.connect()

    def _open_shell(self):
        if not self.adb.ip or not getattr(self, "adb_connected", False):
            self._show_message_box("error", "错误", "请先连接显示器！")
            return
        self.log("正在打开 ADB Shell 终端...")
        shell_args = ["-s", format_adb_serial(self.adb.ip), "shell"]
        shell_cmd = adb_command_text(shell_args)
        if sys.platform == "win32":
            subprocess.Popen(f"start cmd /k {shell_cmd}", shell=True)
        elif sys.platform == "darwin":
            subprocess.Popen(["osascript", "-e", f'tell application "Terminal" to do script "{shell_cmd}"'])
        else:
            launched = False
            for term in ["x-terminal-emulator", "gnome-terminal", "konsole", "xfce4-terminal", "xterm"]:
                if subprocess.run(["which", term], capture_output=True).returncode == 0:
                    if term == "gnome-terminal":
                        subprocess.Popen([term, "--"] + adb_command(shell_args))
                    else:
                        subprocess.Popen([term, "-e", shell_cmd])
                    launched = True
                    break
            if not launched:
                self._show_message_box("error", "错误", f"未找到可用的终端模拟器，请手动在终端中运行: {shell_cmd}")

    def _open_adb_cmd(self):
        if sys.platform != "win32":
            self._show_message_box("error", "错误", "ADB CMD 仅支持 Windows。")
            return
        self.log("正在打开 ADB CMD...")
        adb_path = os.path.abspath(ADB)
        command = (
            "title Mimonitor ADB CMD & "
            f"doskey adb=adb.exe -P {ADB_SERVER_PORT} $*"
        )
        try:
            subprocess.Popen(
                ["cmd.exe", "/k", command],
                cwd=os.path.dirname(adb_path),
                creationflags=CREATE_NEW_CONSOLE,
            )
        except OSError as exc:
            self._show_message_box("error", "错误", f"无法打开 ADB CMD：{exc}")

    def _guardian_shell(self, cmd):
        return self.adb.shell(cmd).strip().replace("\r", "")

    def _read_guardian_status(self):
        script = (
            "printf '__SERVICES__=%s\\n' \"$(settings get secure enabled_accessibility_services 2>/dev/null | tr '\\n' ' ')\"; "
            f"printf '__USER_STATE__=%s\\n' \"$(dumpsys package {GUARDIAN_PACKAGE} 2>/dev/null | grep 'User 0:' | head -n 1 | tr '\\n' ' ')\"; "
            f"printf '__LEGACY__=%s\\n' \"$(pm path {GUARDIAN_LEGACY_PACKAGE} 2>/dev/null | tr '\\n' ' ')\"; "
            f"printf '__INSTALLED__=%s\\n' \"$(pm path {GUARDIAN_PACKAGE} 2>/dev/null | tr '\\n' ' ')\"; "
            f"printf '__PID__=%s\\n' \"$(pidof {GUARDIAN_PACKAGE} 2>/dev/null || true)\"; "
            "printf '__MASK__=%s\\n' \"$(getprop persist.appcontrol_w_mask)\"; "
            "printf '__ADB_EN__=%s\\n' \"$(settings get global adb_enabled)\"; "
            "printf '__ADB_WIFI__=%s\\n' \"$(settings get global adb_wifi_enabled)\"; "
            "printf '__SVC_PORT__=%s\\n' \"$(getprop service.adb.tcp.port)\"; "
            "printf '__PER_PORT__=%s\\n' \"$(getprop persist.adb.tcp.port)\"; "
            "printf '__ADBD__=%s\\n' \"$(getprop init.svc.adbd)\""
        )
        with self.adb.transaction():
            raw = self._guardian_shell(script)
        if not raw or adb_text_has_disconnected_marker(raw):
            raise RuntimeError(raw or "设备未响应")
        fields = {}
        for line in raw.split("\n"):
            key, sep, value = line.strip().partition("=")
            if sep and key.startswith("__") and key.endswith("__"):
                fields[key] = value.strip()
        services = fields.get("__SERVICES__", "")
        user_state = fields.get("__USER_STATE__", "")
        legacy_path = fields.get("__LEGACY__", "")
        status = {
            "installed": "package:" in fields.get("__INSTALLED__", "") or bool(fields.get("__INSTALLED__", "")),
            "pid": fields.get("__PID__", ""),
            "mask": fields.get("__MASK__", ""),
            "adb_enabled": fields.get("__ADB_EN__", ""),
            "adb_wifi_enabled": fields.get("__ADB_WIFI__", ""),
            "service_port": fields.get("__SVC_PORT__", ""),
            "persist_port": fields.get("__PER_PORT__", ""),
            "adbd": fields.get("__ADBD__", ""),
            "accessibility": GUARDIAN_ACCESSIBILITY in services,
            "stopped": "stopped=false" in user_state,
            "legacy_installed": "package:" in legacy_path,
        }
        # adb_wifi_enabled 由固件按 BSSID 管理、5G 下会反复置 0，不影响 5555 TCP ADB，故不参与健康判定。
        status["ok"] = (
            status["installed"] and bool(status["pid"]) and
            status["adb_enabled"] == "1" and
            status["service_port"] == "5555" and status["persist_port"] == "5555" and
            status["adbd"] == "running" and status["accessibility"] and
            status["mask"] == "-134250497" and status["stopped"] and
            not status["legacy_installed"]
        )
        return status

    def _apply_guardian_status(self, status):
        label = getattr(self, "guardian_status_label", None)
        if not label:
            return
        if "error" in status:
            label.setText(f"状态：检测失败 - {status['error']}")
            label.setStyleSheet("color: #ff6b5f; font-size: 13px;")
            return
        if status.get("deploying"):
            label.setText("状态：正在部署/修复...")
            label.setStyleSheet("color: #d89614; font-size: 13px;")
            return
        if status.get("checking"):
            label.setText("状态：正在检测...")
            label.setStyleSheet("color: #d89614; font-size: 13px;")
            return
        if status.get("starting"):
            label.setText("状态：正在启动保活...")
            label.setStyleSheet("color: #d89614; font-size: 13px;")
            return

        if status.get("legacy_installed"):
            # 旧包还在时先报"需要升级"，不要显示成"正常运行"——两个 guardian 并存
            # 会互相打架，而新包是否健康在这一刻并不重要。
            text = "状态：检测到旧版本 AdbGuardian，需要升级"
            color = "#d89614"
        elif status.get("ok"):
            text = "状态：正常运行，ADB 保活已启用"
            color = "#20c46b"
        elif not status.get("installed"):
            text = "状态：未安装 AdbGuardian"
            color = "#ff6b5f"
        else:
            missing = []
            if not status.get("pid"):
                missing.append("进程未运行")
            if not status.get("accessibility"):
                missing.append("辅助功能未启用")
            if status.get("mask") != "-134250497":
                missing.append("休眠保护未写入")
            if status.get("adb_enabled") != "1":
                missing.append("ADB 开关异常")
            if status.get("service_port") != "5555" or status.get("persist_port") != "5555":
                missing.append("端口异常")
            if status.get("adbd") != "running":
                missing.append("adbd 未运行")
            if not status.get("stopped"):
                missing.append("保活应用被系统停止")
            text = "状态：" + ("，".join(missing) if missing else "已安装，等待复检")
            color = "#d89614"
        label.setText(text)
        label.setStyleSheet(f"color: {color}; font-size: 13px;")

    def _check_guardian_status(self):
        if not self.check_connection():
            return
        self.guardian_status_signal.emit({"checking": True})

        def do():
            try:
                status = self._read_guardian_status()
                self.guardian_status_signal.emit(status)
                self.log("ADB 保活守护状态检测完成")
                if status.get("legacy_installed"):
                    self.log(f"检测到旧版本 AdbGuardian（{GUARDIAN_LEGACY_PACKAGE}），等待用户确认升级")
                    self.guardian_migration_prompt_signal.emit()
            except Exception as e:
                self.guardian_status_signal.emit({"error": str(e)})
                self.log(f"ADB 保活守护状态检测失败: {e}")

        async_run(do)

    def _clean_legacy_guardian_accessibility(self):
        """摘掉旧包在 accessibility 列表里的条目（短形式与全形式都要清）。

        必须在卸载旧包之前做：卸载后残留条目仍留在列表里，会指向一个不存在的
        组件。用包名前缀整体过滤，比逐条匹配更稳。
        """
        current = self._guardian_shell("settings get secure enabled_accessibility_services 2>/dev/null")
        updated, changed = strip_guardian_package_from_accessibility(current, GUARDIAN_LEGACY_PACKAGE)
        if changed:
            self.adb.shell(f"settings put secure enabled_accessibility_services '{updated}'")
            self.log(f"已清理旧包的辅助功能条目（{GUARDIAN_LEGACY_PACKAGE}）")
        return changed

    def _enable_guardian_accessibility(self):
        with self.adb.transaction():
            current = self._guardian_shell("settings get secure enabled_accessibility_services 2>/dev/null")
            if current in ("", "null"):
                new_services = GUARDIAN_ACCESSIBILITY
            elif GUARDIAN_ACCESSIBILITY in current.split(":"):
                new_services = current
            else:
                new_services = f"{current}:{GUARDIAN_ACCESSIBILITY}"
            self.adb.shell(f"settings put secure enabled_accessibility_services '{new_services}'")
            self.adb.shell("settings put secure accessibility_enabled 1")

    def _start_guardian_commands(self):
        with self.adb.transaction():
            self.adb.shell(f"am start -n {GUARDIAN_MAIN_ACTIVITY} >/dev/null")
            self.adb.shell(f"am broadcast -a {GUARDIAN_PACKAGE}.ACTION_KEEP_ALIVE -p {GUARDIAN_PACKAGE} >/dev/null")

    def _start_guardian(self):
        if not self.check_connection():
            return
        self.guardian_status_signal.emit({"starting": True})

        def do():
            try:
                self._enable_guardian_accessibility()
                self._start_guardian_commands()
                time.sleep(2)
                self.guardian_status_signal.emit(self._read_guardian_status())
                self.log("ADB 保活守护已启动")
            except Exception as e:
                self.guardian_status_signal.emit({"error": str(e)})
                self.log(f"启动 ADB 保活守护失败: {e}")

        async_run(do)

    def _guardian_install_and_configure(self, apk_path):
        """安装/覆盖安装 APK 并完成授权、白名单、辅助功能、启动。"""
        serial = format_adb_serial(self.adb.ip)
        r = adb_run(["-s", serial, "install", "-r", "-d", apk_path], timeout=90)
        if "Success" not in r:
            raise RuntimeError(r or "adb install 没有返回成功")
        self.adb.shell(f"pm grant {GUARDIAN_PACKAGE} android.permission.WRITE_SECURE_SETTINGS 2>/dev/null || true")
        self.adb.shell(f"cmd deviceidle whitelist +{GUARDIAN_PACKAGE} 2>/dev/null || true")
        self.adb.shell("cmd wifi set-ipreach-disconnect enabled 2>/dev/null || true")
        self._enable_guardian_accessibility()
        self._start_guardian_commands()

    def _run_guardian_deployment(self, *, action_label, start_log, ok_title, ok_msg, warn_msg, fail_title):
        if not self.check_connection():
            return
        apk_path = get_guardian_apk_path()
        if not os.path.exists(apk_path):
            self._show_message_box("error", "缺少 APK", f"找不到保活 APK：{apk_path}")
            return
        intent_generation, intent_ip = _capture_intent_snapshot(self)
        self.guardian_status_signal.emit({"deploying": True})
        self.log(start_log)

        def do():
            try:
                with self.adb.transaction():
                    if not _is_intent_snapshot_current(self, intent_generation, intent_ip):
                        return
                    legacy = self._guardian_shell(f"pm path {GUARDIAN_LEGACY_PACKAGE} 2>/dev/null")
                    if adb_text_has_disconnected_marker(legacy):
                        raise RuntimeError(legacy)
                    if "package:" in legacy:
                        if action_label == "部署":
                            self.log(f"检测到旧版本 {GUARDIAN_LEGACY_PACKAGE}，先清理再部署")
                        self._clean_legacy_guardian_accessibility()
                        self.adb.shell(f"cmd deviceidle whitelist -{GUARDIAN_LEGACY_PACKAGE} 2>/dev/null || true")
                        removed = adb_run(
                            ["-s", format_adb_serial(self.adb.ip), "uninstall", GUARDIAN_LEGACY_PACKAGE],
                            timeout=90,
                        )
                        if adb_text_has_disconnected_marker(removed) or "Success" not in removed:
                            raise RuntimeError(removed or f"卸载 {GUARDIAN_LEGACY_PACKAGE} 失败")
                        self.log(f"已卸载旧版本 {GUARDIAN_LEGACY_PACKAGE}")
                    self._guardian_install_and_configure(apk_path)

                # 释放 ADB 锁再等待 adbd 重启，避免阻塞其它急需取消的操作
                time.sleep(3)
                if not _is_intent_snapshot_current(self, intent_generation, intent_ip):
                    return

                with self.adb.transaction():
                    if not _is_intent_snapshot_current(self, intent_generation, intent_ip):
                        return
                    reconnected, state = self.adb.reconnect()
                    if not reconnected:
                        raise RuntimeError(f"重连显示器失败 ({state})")
                    if not _is_intent_snapshot_current(self, intent_generation, intent_ip):
                        return
                    status = self._read_guardian_status()
                if not _is_intent_snapshot_current(self, intent_generation, intent_ip):
                    return
                self.guardian_status_signal.emit(status)
                if status.get("ok"):
                    self.message_signal.emit("info", ok_title, ok_msg)
                else:
                    self.message_signal.emit("warn", ok_title, warn_msg)
                self.log(f"ADB 保活守护{action_label}完成")
            except Exception as e:
                if not _is_intent_snapshot_current(self, intent_generation, intent_ip):
                    return
                self.guardian_status_signal.emit({"error": str(e)})
                self.message_signal.emit("error", fail_title, f"ADB 保活守护{action_label}失败: {e}")
                self.log(f"ADB 保活守护{action_label}失败: {e}")

        async_run(do)

    def _migrate_guardian(self):
        """从旧包名迁移到新包名。"""
        self._run_guardian_deployment(
            action_label="升级",
            start_log=f"正在把 ADB 保活守护从 {GUARDIAN_LEGACY_PACKAGE} 升级到 {GUARDIAN_PACKAGE} ...",
            ok_title="升级完成",
            ok_msg="ADB 保活守护已升级并正常运行。",
            warn_msg="新版本已部署，部分状态需要复检。",
            fail_title="升级失败",
        )

    def _deploy_guardian(self):
        self._run_guardian_deployment(
            action_label="部署",
            start_log="正在部署 ADB 保活守护...",
            ok_title="部署完成",
            ok_msg="ADB 保活守护已部署并正常运行。",
            warn_msg="ADB 保活守护已部署，但部分状态仍需复检。",
            fail_title="部署失败",
        )

    def _install_apk(self):
        if not self.adb.ip or not getattr(self, "adb_connected", False):
            self._show_message_box("error", "错误", "请先连接显示器！")
            return
        if getattr(self, "_apk_install_in_progress", False):
            self.log("已有 APK 安装在进行中，请等待完成")
            return
        apk_path, _ = QFileDialog.getOpenFileName(self, "选择要安装的 APK 文件", "", "APK Files (*.apk)")
        if apk_path:
            apk_name = os.path.basename(apk_path)
            intent_generation, intent_ip = _capture_intent_snapshot(self)
            self._apk_install_in_progress = True
            self.log(f"正在安装: {apk_name} ...")
            self.apk_install_dialog = InstallProgressDialog(apk_name, self)
            self.apk_install_dialog.show()
            def do():
                try:
                    serial = format_adb_serial(intent_ip or self.adb.ip)
                    r = adb_run(["-s", serial, "install", "-r", apk_path], timeout=60)
                    if not _is_intent_snapshot_current(self, intent_generation, intent_ip) or not getattr(self, "adb_connected", True):
                        self.apk_install_finished.emit(False, apk_name, "连接已断开，安装结果已作废")
                        return
                    if "Success" in r:
                        self.apk_install_finished.emit(True, apk_name, "")
                    else:
                        self.apk_install_finished.emit(False, apk_name, r.strip())
                except Exception as exc:
                    self.apk_install_finished.emit(False, apk_name, str(exc))
            async_run(do)

    def _on_apk_install_finished(self, ok, apk_name, detail):
        self._apk_install_in_progress = False
        dialog = getattr(self, "apk_install_dialog", None)
        if dialog:
            dialog.accept()
            dialog.deleteLater()
            self.apk_install_dialog = None
        if getattr(self, "_cleanup_done", False):
            return

        if ok:
            self.log("APK 安装成功")
            self._show_message_box("info", "安装成功", f"应用 {apk_name} 安装成功！")
        else:
            self.log("APK 安装失败")
            self._show_message_box("error", "安装失败", f"安装失败: {detail[:1800]}")

    def _force_slider_handle_update(self, slider):
        adjust_handle = getattr(slider, "_adjustHandlePos", None)
        if callable(adjust_handle):
            adjust_handle()
        handle = getattr(slider, "handle", None)
        if handle:
            handle.update()
        slider.update()

    def _sync_slider_value(self, slider, label_widget, value):
        value = max(slider.minimum(), min(slider.maximum(), int(value)))
        for name, pair in getattr(self, "sliders", {}).items():
            if pair and pair[0] is slider:
                timer = getattr(self, "_slider_debounce_timers", {}).get(name)
                if timer is not None:
                    timer.stop()
                break
        was_blocked = slider.blockSignals(True)
        try:
            if slider.isSliderDown():
                slider.setSliderDown(False)
            slider.setValue(value)
            slider.setSliderPosition(value)
        finally:
            slider.blockSignals(was_blocked)
        label_widget.setText(str(value))
        self._force_slider_handle_update(slider)
        QTimer.singleShot(0, lambda s=slider: self._force_slider_handle_update(s))
        QTimer.singleShot(80, lambda s=slider: self._force_slider_handle_update(s))

    def _apply_polled_values(self, vals):
        from .core import is_screen_off_online
        if is_screen_off_online(vals):
            self.current_vals["power_picture_off"] = 0
            update_hint = getattr(self, "_update_picture_mode_hint", None)
            active_scene = getattr(self, "_active_picture_scene_mode", None)
            if callable(update_hint):
                update_hint(active_scene() if callable(active_scene) else None)
            return
        if "power_picture_off" in vals:
            self.current_vals["power_picture_off"] = 1
        # settings 中的 picture_color_temperature 已经是小米层枚举值；
        # 只有 JNI 的 g_video__clr_temp 读数才需要从 MTK 枚举转换。
        if SOUND_OUTPUT_SETTINGS_KEY in vals:
            normalized_sound = normalize_sound_output_value(vals[SOUND_OUTPUT_SETTINGS_KEY])
            if normalized_sound is not None:
                vals = dict(vals)
                vals[SOUND_OUTPUT_SETTINGS_KEY] = normalized_sound
        self.current_vals.update(vals)
        slider_mappings = {
            "xiaomi_picture_backlight": "backlight",
            "picture_backlight": "backlight",
            "picture_brightness": "black_level",
            "picture_contrast": "contrast",
            "picture_saturation": "saturation",
            "picture_hue": "hue",
            "picture_sharpness": "sharpness",
            "picture_red_gain": "red_gain",
            "picture_green_gain": "green_gain",
            "picture_blue_gain": "blue_gain",
            "atmosphere_light_illumination": "atmosphere_illumination",
            "volume_music_speaker": "volume_music_speaker",
        }
        synced_sliders = set()
        for k, name in slider_mappings.items():
            if name in synced_sliders:
                continue
            if k in vals and name in self.sliders:
                val = vals[k]
                if isinstance(val, int):
                    display_val = val + 1 if k == "atmosphere_light_illumination" else val
                    slider, label_widget = self.sliders[name]
                    if not slider.isSliderDown():
                        self._sync_slider_value(slider, label_widget, display_val)
                    synced_sliders.add(name)

        for key, btn_map in self.state_buttons.items():
            if key in vals:
                active_val = vals[key]
                for val, btn in btn_map.items():
                    self._highlight_btn(btn, str(active_val) == str(val))
                if key == "picture_color_temperature":
                    self._update_color_gain_visibility(active_val)

        if "tv_picture_light_sensor" in vals:
            self._sync_light_sensor_switch(str(vals["tv_picture_light_sensor"]).strip() == "1")

        if "picture_preset_scenario" in vals or "picture_mode" in vals:
            self._highlight_mode(self._active_picture_scene_mode())

        if "mitv.tvplayer.hdmi.last.source" in vals:
            sid = vals["mitv.tvplayer.hdmi.last.source"]
            self.source_var_text = self._source_names.get(sid, f"未知 ({sid})")
            self.source_label.setText(self.source_var_text)

        if SOUND_OUTPUT_SETTINGS_KEY in vals:
            sound_val = vals[SOUND_OUTPUT_SETTINGS_KEY]
            sound_label = getattr(self, "sound_output_label", None)
            if sound_label is not None:
                sound_label.setText(format_sound_output_label(sound_val))

        if "media_muted" in vals:
            mute_btn = getattr(self, "sound_mute_btn", None)
            highlight = getattr(self, "_highlight_btn", None)
            if mute_btn is not None and callable(highlight):
                highlight(mute_btn, bool(vals["media_muted"]))

        update_game_hint = getattr(self, "_update_game_mode_hint", None)
        if callable(update_game_hint):
            update_game_hint()

        # 拿到新鲜的 picture_mode + front_sight_index 后按模式纠正准星
        reconcile_crosshair = getattr(self, "_reconcile_crosshair_mode_state", None)
        if callable(reconcile_crosshair) and (
            "picture_mode" in vals or "front_sight_index" in vals
        ):
            reconcile_crosshair()

    def _apply_polled_jni_values(self, vals):
        self.current_vals.update(vals)
        if "g_disp__disp_back_light" in vals and "backlight" in self.sliders:
            val = vals["g_disp__disp_back_light"]
            slider, label_widget = self.sliders["backlight"]
            if not slider.isSliderDown() and (
                slider.value() != int(val) or label_widget.text() != str(int(val))
            ):
                self._sync_slider_value(slider, label_widget, val)

        for key in ("mode_320", "freesync"):
            if key in vals and key in self.state_buttons:
                active_val = vals[key]
                for val, btn in self.state_buttons[key].items():
                    self._highlight_btn(btn, str(active_val) == str(val))

    def _on_page_changed(self, index):
        page = self.stackedWidget.widget(index)
        if not page:
            return
        name = page.objectName()
        if name != "sourcePage":
            self._stop_source_polling()
        # 未连接时阻止进入需要连接的页面
        if name in self._PAGES_NEED_CONNECTION and not getattr(self, "adb_connected", False):
            self.message_signal.emit("warn", "未连接显示器", "请先在主页连接显示器！")
            # 跳回主页
            for i in range(self.stackedWidget.count()):
                w = self.stackedWidget.widget(i)
                if w and w.objectName() == "homePage":
                    self.stackedWidget.setCurrentIndex(i)
                    return
        if name == "presetPage" and not getattr(self, "_preset_notice_shown_this_session", False):
            show_notice = getattr(self, "_maybe_show_preset_edit_merged_notice", None)
            if callable(show_notice):
                QTimer.singleShot(150, show_notice)
        if name in self._page_data_keys and name not in self._page_loaded and name not in self._page_loading:
            self._refresh_page_data(name)

    def _read_picture_values(self):
        """在同一个 ADB 事务里读一份画面页的完整快照，返回生效值。

        与 `_refresh_page_data("picturePage")` 同口径：批量读 settings + 批量读 JNI，
        再由 `apply_picture_jni_overrides` 让 JNI 值覆盖 settings（JNI 才是硬件真实
        状态）。预设的「保存当前设置」和应用前的「撤销快照」都用这个。

        调用方负责确认已连接；本函数会在失败时抛异常。
        """
        values = {}
        with self.adb.transaction():
            preset_settings_keys = (
                PICTURE_PRESET_SETTINGS_KEYS
                + GAME_FEATURE_KEYS
                + MONITOR_MENU_KEYS
                + SCREEN_LIGHT_KEYS
            )
            used_daemon = False
            settings_map = {}
            jni_map = {}
            flags_map = {}
            seen_settings = set()

            if (
                _is_daemon_adb(self.adb)
                and callable(getattr(self.adb, "daemon_query", None))
            ):
                query_settings = tuple(
                    dict.fromkeys(
                        preset_settings_keys
                        + ("mitv.tvplayer.hdmi.last.source", SOUND_OUTPUT_SETTINGS_KEY)
                    )
                )
                query_jni = tuple(
                    dict.fromkeys(
                        tuple(PICTURE_PRESET_JNI_KEYS)
                        + (
                            "g_video__freesync_switch",
                            "g_fusion_picture__hdmi_edid_version",
                            "g_video__dp_adaptive_sync",
                            "g_fusion_picture__dp_edid_version",
                        )
                    )
                )
                try:
                    snap = self.adb.daemon_query(
                        settings_keys=query_settings,
                        jni_keys=query_jni,
                        flags=("volume", "muted"),
                        check=False,
                    )
                except Exception:
                    snap = None
                if snap is not None and any(
                    k in (snap.get("jni") or {}) for k in PICTURE_PRESET_JNI_KEYS
                ):
                    used_daemon = True
                    settings_map = snap.get("settings") or {}
                    jni_map = dict(snap.get("jni") or {})
                    flags_map = snap.get("flags") or {}
                    for key in preset_settings_keys:
                        _assign_snapshot_setting(values, key, settings_map.get(key))
                    apply_picture_jni_overrides(values, jni_map)
                    seen_settings = set(settings_map.keys())

            if not used_daemon:
                keys_str = " ".join(preset_settings_keys)
                out = self.adb.shell(
                    f"for k in {keys_str}; do echo $k=$(settings get global $k); done",
                    check=True,
                )
                for line in out.split("\n"):
                    key, sep, raw = line.strip().partition("=")
                    if not sep or not key:
                        continue
                    _assign_snapshot_setting(values, key, raw)
                jni_vals = self.adb.jni_batch_get_or_single(PICTURE_PRESET_JNI_KEYS, check=True)
                apply_picture_jni_overrides(values, jni_vals)
                seen_settings = {
                    line.split("=", 1)[0].strip()
                    for line in (out or "").splitlines()
                    if "=" in line
                }

            for k in GAME_FEATURE_KEYS + MONITOR_MENU_KEYS:
                if k in seen_settings:
                    values.setdefault(k, 0)
            if "atmosphere_light_switcher_pm2" in seen_settings:
                for k in SCREEN_LIGHT_KEYS:
                    values.setdefault(k, SCREEN_LIGHT_DEFAULTS[k])

            source = settings_map.get("mitv.tvplayer.hdmi.last.source") if used_daemon else None
            if source is None:
                source = self.adb.get("mitv.tvplayer.hdmi.last.source", check=True)
            values.update(
                _resolve_mode_320_and_freesync_from_adb(
                    self.adb, source, jni_map=jni_map if used_daemon else None, strict_hdmi=True
                )
            )
            raw_sound = settings_map.get(SOUND_OUTPUT_SETTINGS_KEY) if used_daemon else None
            if raw_sound is None:
                raw_sound = self.adb.get(SOUND_OUTPUT_SETTINGS_KEY, check=True)
            sound_val = normalize_sound_output_value(raw_sound)
            if sound_val is not None:
                values[SOUND_OUTPUT_SETTINGS_KEY] = sound_val
            _apply_source_media_flags(
                values, flags_map=flags_map if used_daemon else None, adb=self.adb
            )
        return values

    def _refresh_page_data(self, page_name, silent=False):
        if not getattr(self, "adb_connected", False):
            return
        if page_name in self._page_loading:
            return
        refresh_seq = getattr(self, "_picture_mode_switch_seq", 0) if page_name == "picturePage" else None
        intent_generation, intent_ip = _capture_intent_snapshot(self)
        page_label = format_page_display_name(page_name)
        self._page_loading.add(page_name)
        self._page_loading_busy_deadline = time.monotonic() + 4.0
        self._mark_adb_busy(4.0)
        if not silent:
            self._show_loading_overlay(page_name)
        emit_detail_log(self, f"正在刷新「{page_label}」数据...")

        def do():
            loaded = False
            try:
                if not _is_intent_snapshot_current(self, intent_generation, intent_ip):
                    return
                cfg = self._page_data_keys[page_name]
                settings_vals = {}
                jni_vals = {}

                # 页面中的多项读取必须来自同一设备快照，避免写操作穿插后混合新旧值。
                with self.adb.transaction():
                    if not _is_intent_snapshot_current(self, intent_generation, intent_ip):
                        return
                    settings_keys = list(cfg.get("settings", []))
                    jni_keys = list(cfg.get("jni", []))
                    used_daemon = False

                    if (
                        _is_daemon_adb(self.adb)
                        and callable(getattr(self.adb, "daemon_query", None))
                    ):
                        query_jni = list(jni_keys)
                        if cfg.get("jni_mode"):
                            for k in (
                                "g_fusion_picture__dp_edid_version",
                                "g_video__dp_adaptive_sync",
                                "g_fusion_picture__hdmi_edid_version",
                                "g_video__freesync_switch",
                            ):
                                if k not in query_jni:
                                    query_jni.append(k)
                        flags = ("volume", "muted") if page_name == "sourcePage" else ()
                        try:
                            snap = self.adb.daemon_query(
                                settings_keys=settings_keys,
                                jni_keys=query_jni,
                                flags=flags,
                                check=False,
                            )
                        except Exception:
                            snap = None
                        if (
                            snap is not None
                            and (not settings_keys or bool(snap.get("settings")))
                            and (not (jni_keys or cfg.get("jni_mode")) or bool(snap.get("jni")))
                        ):
                            used_daemon = True
                            settings_map = snap.get("settings") or {}
                            jni_map = dict(snap.get("jni") or {})
                            flags_map = snap.get("flags") or {}
                            for k in settings_keys:
                                _assign_snapshot_setting(settings_vals, k, settings_map.get(k))
                            if page_name == "gamePage":
                                for key in GAME_FEATURE_KEYS:
                                    settings_vals.setdefault(key, 0)
                            if page_name == "sourcePage":
                                _apply_source_media_flags(settings_vals, flags_map=flags_map, adb=self.adb)

                            jni_batch_vals = {k: jni_map[k] for k in jni_keys if k in jni_map}
                            jni_vals.update(apply_picture_jni_overrides(settings_vals, jni_batch_vals))

                            if cfg.get("jni_mode"):
                                jni_vals.update(
                                    _parse_mode_320_and_freesync(
                                        settings_vals.get("mitv.tvplayer.hdmi.last.source"),
                                        jni_map,
                                    )
                                )

                    if not used_daemon:
                        if not _is_intent_snapshot_current(self, intent_generation, intent_ip):
                            return
                        if settings_keys:
                            keys_str = " ".join(settings_keys)
                            cmd = f"for k in {keys_str}; do echo $k=$(settings get global $k); done"
                            res = self.adb.shell(cmd)
                            if (
                                not _is_intent_snapshot_current(self, intent_generation, intent_ip)
                                or not str(res or "").strip()
                                or adb_text_has_disconnected_marker(res)
                            ):
                                return
                            for line in res.split("\n"):
                                if "=" in line:
                                    parts = line.strip().split("=", 1)
                                    if len(parts) == 2:
                                        _assign_snapshot_setting(settings_vals, parts[0], parts[1])
                            if not settings_vals:
                                return

                        if page_name == "gamePage":
                            for key in GAME_FEATURE_KEYS:
                                settings_vals.setdefault(key, 0)

                        if page_name == "sourcePage":
                            _apply_source_media_flags(settings_vals, flags_map=None, adb=self.adb)

                        jni_batch_vals = {}
                        if jni_keys:
                            jni_batch_vals = self.adb.jni_batch_get_or_single(jni_keys)

                        jni_vals.update(apply_picture_jni_overrides(settings_vals, jni_batch_vals))

                        if cfg.get("jni_mode"):
                            jni_vals.update(
                                _resolve_mode_320_and_freesync_from_adb(
                                    self.adb,
                                    settings_vals.get("mitv.tvplayer.hdmi.last.source"),
                                    jni_map=None,
                                    strict_hdmi=False,
                                )
                            )

                if page_name == "picturePage" and refresh_seq != getattr(self, "_picture_mode_switch_seq", 0):
                    self.log("已丢弃过期的画面设置刷新结果")
                    return
                if not _is_intent_snapshot_current(self, intent_generation, intent_ip):
                    return

                # 应用数据到 UI（息屏在线时仅交给 _apply_polled_values 标记状态，不下发 JNI 背光覆盖）
                from .core import is_screen_off_online
                if settings_vals:
                    self.values_signal.emit(settings_vals)
                if jni_vals and not is_screen_off_online(settings_vals):
                    self.jni_values_signal.emit(jni_vals)

                loaded = True
                emit_detail_log(self, f"「{page_label}」数据刷新完成")
            except Exception as e:
                self.log(f"「{page_label}」数据刷新失败: {e}")
                print(f"Page data refresh error: {e}")
            finally:
                self.page_refresh_finished.emit(page_name, loaded)

        async_run(do)

    def _finish_page_refresh(self, page_name, loaded):
        if (
            loaded
            and getattr(self, "adb_connected", True)
            and not _adb_has_cleared_ip(getattr(self, "adb", None))
        ):
            self._page_loaded.add(page_name)
        self._page_loading.discard(page_name)
        # 页面刷新在 Daemon 模式下通常百毫秒内结束；若无更高优先级的长任务持锁，
        # 立即释放 4 秒保护窗，避免后续验证回读被自己卡住。
        if (
            not self._page_loading
            and getattr(self, "_adb_busy_until", 0.0)
            <= getattr(self, "_page_loading_busy_deadline", 0.0) + 0.05
        ):
            self._adb_busy_until = 0.0
        self._hide_loading_overlay(page_name)

    def _show_loading_overlay(self, page_name):
        pages = {
            "picturePage": self.picture_page,
            "gamePage": self.game_page,
            "sourcePage": self.source_page,
        }
        page = pages.get(page_name)
        if not page:
            return
        # 先隐藏并清理已有的 overlay，防止重复创建导致泄漏
        for child in page.findChildren(QWidget):
            if child.objectName() == "_loading_overlay":
                child.hide()
                child.deleteLater()
        overlay = QWidget(page)
        overlay.setObjectName("_loading_overlay")
        overlay.setStyleSheet("background-color: rgba(0, 0, 0, 120);")
        overlay.setGeometry(page.rect())
        
        # Centering using layout
        lay = QVBoxLayout(overlay)
        label = BodyLabel("正在刷新数据...", overlay)
        label.setStyleSheet("color: white; font-size: 16px; background: transparent;")
        label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        lay.addWidget(label, 0, Qt.AlignmentFlag.AlignCenter)
        
        if getattr(page, "_loading_overlay_filter", None) is None:
            resize_filter = OverlayResizeFilter(page)
            page._loading_overlay_filter = resize_filter
            page.installEventFilter(resize_filter)
        
        overlay.show()
        overlay.raise_()

    def _hide_loading_overlay(self, page_name):
        pages = {
            "picturePage": self.picture_page,
            "gamePage": self.game_page,
            "sourcePage": self.source_page,
        }
        page = pages.get(page_name)
        if not page:
            return
        for child in page.findChildren(QWidget):
            if child.objectName() == "_loading_overlay":
                child.hide()
                child.deleteLater()

    def _force_refresh_page(self, page_name, silent=False):
        self._page_loaded.discard(page_name)
        self._refresh_page_data(page_name, silent=silent)

    def _refresh_pages(self, page_names, delay_ms=0, force=False, silent=False):
        """刷新多个页面数据。

        force=True：立即清缓存并强制回读（用于设置改动后同步真实值，
        立即清缓存可避免延迟窗口内切过去看到旧值）；
        force=False：只加载尚未加载 / 未在加载中的页面（用于连接后预加载，
        不会与当前页已触发的加载重复）。
        """
        if force:
            for page_name in page_names:
                self._page_loaded.discard(page_name)

        def do_refresh():
            if not getattr(self, "adb_connected", False):
                return
            for page_name in page_names:
                if force:
                    self._force_refresh_page(page_name, silent=silent)
                elif page_name not in self._page_loaded and page_name not in self._page_loading:
                    self._refresh_page_data(page_name, silent=silent)

        if delay_ms > 0:
            QTimer.singleShot(delay_ms, do_refresh)
        else:
            do_refresh()

    def _emit_daemon_watch_event(self, ip, key, value):
        if getattr(self, "_cleanup_done", False):
            return
        sig = getattr(self, "daemon_event_signal", None)
        if sig is not None:
            try:
                sig.emit(str(ip or ""), str(key or ""), str(value or ""))
            except RuntimeError:
                pass

    def _has_active_slider_drag(self):
        for pair in getattr(self, "sliders", {}).values():
            try:
                slider = pair[0]
                if slider is not None and slider.isSliderDown():
                    return True
            except Exception:
                continue
        return False

    def _on_daemon_watch_event(self, ip, key, value):
        if getattr(self, "_cleanup_done", False) or not getattr(self, "adb_connected", False):
            return
        current_ip = str(getattr(getattr(self, "adb", None), "ip", "") or "").strip()
        if not current_ip or current_ip != str(ip or "").strip():
            return
        # 自写回声抑制：本机刚发起写操作后的 1.6s 内忽略设备侧回报，避免重复刷新或打断连按/渐变
        last_write = float(getattr(getattr(self, "adb", None), "last_write_monotonic", 0.0) or 0.0)
        if (time.monotonic() - last_write) < 1.6:
            return
        if self._has_active_slider_drag():
            return
        # 若单值 settings 与缓存完全一致且非模式/场景/息屏/色温联动键，无需整页重刷
        if (
            not str(key).startswith("jni:")
            and key not in ("picture_mode", "picture_preset_scenario", "power_picture_off", "picture_color_temperature")
            and key in getattr(self, "current_vals", {})
            and str(self.current_vals.get(key)) == str(value)
        ):
            return
        from .core import classify_watched_key_pages
        pages = classify_watched_key_pages(key)
        if not pages:
            return
        pending = getattr(self, "_pending_watch_pages", None)
        if pending is None:
            pending = set()
            self._pending_watch_pages = pending
        pending.update(pages)
        timer = getattr(self, "_daemon_watch_debounce_timer", None)
        if timer is not None:
            timer.start(300)
        else:
            self._flush_watched_page_refreshes()

    def _flush_watched_page_refreshes(self):
        pending = getattr(self, "_pending_watch_pages", None)
        if not pending:
            return
        pages = list(pending)
        pending.clear()
        if getattr(self, "_cleanup_done", False) or not getattr(self, "adb_connected", False):
            return
        last_write = float(getattr(getattr(self, "adb", None), "last_write_monotonic", 0.0) or 0.0)
        if (time.monotonic() - last_write) < 1.6 or self._has_active_slider_drag():
            return
        # 当前可见页面优先刷新，其余受影响页面一并静默同步
        current_page_name = None
        stacked = getattr(self, "stackedWidget", None)
        if stacked is not None and stacked.currentWidget() is not None:
            current_page_name = stacked.currentWidget().objectName()
        ordered = []
        if current_page_name and current_page_name in pages:
            ordered.append(current_page_name)
        for p in ("picturePage", "gamePage", "sourcePage", "lightPage"):
            if p in pages and p not in ordered:
                ordered.append(p)
        if ordered:
            emit_detail_log(self, f"检测到显示器侧变更，自动同步: {', '.join(ordered)}")
            self._refresh_pages(ordered, delay_ms=0, force=True, silent=True)
