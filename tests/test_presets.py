import unittest


class FakeAdb:
    """记录调用序列的假 adb，只实现 presets.py 用到的那几个方法。"""

    def __init__(self, fail_on=None, source="23"):
        self.calls = []
        self.fail_on = fail_on or set()
        self.source = source

    def _record(self, name, *args, **kwargs):
        self.calls.append((name,) + args)
        if name in self.fail_on:
            raise RuntimeError(f"{name} 故意失败")

    def put(self, key, value, check=False):
        self._record("put", key, value, check)

    def jni_set(self, key, val, upd=3, check=False):
        self._record("jni_set", key, val, upd, check)

    def get(self, key, check=False):
        self._record("get", key, check)
        return self.source

    def refresh_pq(self, check=False):
        self._record("refresh_pq", check)

    def jni_set_color_gains(self, red, green, blue, check=False):
        self._record("jni_set_color_gains", red, green, blue, check)

    def hdr_tone_mapping(self, val, upd=3, check=False):
        self._record("hdr_tone_mapping", val, upd, check)

    def set_sound_output(self, device_id, check=False):
        self._record("set_sound_output", device_id, check)

    def set_media_volume(self, value, unmute_first=False, show_ui=False, check=False):
        self._record("set_media_volume", value, unmute_first, show_ui, check)

    def set_media_muted(self, muted, show_ui=False, check=False):
        self._record("set_media_muted", muted, show_ui, check)

    def colorful_led(self, action, *args, check=False):
        self._record("colorful_led", action, *args, check)

    def check_and_heal_jar(self):
        self._record("check_and_heal_jar")


def full_values(
    mode=14,
    color_temp=1,
    light_sensor=0,
    freesync=0,
    mode_320=0,
    sound_output=8,
    memc=2,
    front_sight_index=0,
    mt_game_dynamic_ft=0,
    mt_game_scope=0,
    mt_game_scope_night=0,
    monitor_menu_fps_counter=0,
    monitor_menu_stopwatch=0,
    monitor_menu_timer=0,
    volume_music_speaker=50,
    media_muted=0,
    screen_light_mode=4,
    screen_light_illumination=9,
    screen_light_color_temp=1,
    screen_light_color_value=0,
):
    """一套完整可用的值（含画面、320Hz/FreeSync、游戏工具、菜单工具、音频与屏幕灯）。"""
    return {
        "freesync": freesync,
        "mode_320": mode_320,
        "mitv.settings.db.sound.device.output_device": sound_output,
        "picture_mode": mode,
        "tv_picture_light_sensor": light_sensor,
        "picture_backlight": 52,
        "xiaomi_picture_backlight": 52,
        "picture_brightness": 50,
        "picture_contrast": 60,
        "picture_saturation": 55,
        "picture_hue": 50,
        "picture_sharpness": 5,
        "picture_color_temperature": color_temp,
        "picture_red_gain": 1024,
        "picture_green_gain": 1034,
        "picture_blue_gain": 1014,
        "picture_local_dimming": 3,
        "tv_picture_video_local_dimming": 3,
        "picture_hdr_tone_mapping": 5,
        "settings_display_hdr_color_tone": 0,
        "picture_dynamic_definition": 2,
        "tv_picture_advance_video_mjc_effect": memc,
        "picture_response_time": 3,
        "tv_picture_advanced_video_color_space": 6,
        "tv_picture_video_color_space": 6,
        "front_sight_index": front_sight_index,
        "mt_game_dynamic_ft": mt_game_dynamic_ft,
        "mt_game_scope": mt_game_scope,
        "mt_game_scope_night": mt_game_scope_night,
        "monitor_menu_fps_counter": monitor_menu_fps_counter,
        "monitor_menu_stopwatch": monitor_menu_stopwatch,
        "monitor_menu_timer": monitor_menu_timer,
        "volume_music_speaker": volume_music_speaker,
        "media_muted": media_muted,
        "atmosphere_light_switcher_pm2": screen_light_mode,
        "atmosphere_light_illumination": screen_light_illumination,
        "atmosphere_light_color_temp": screen_light_color_temp,
        "atmosphere_light_color_value": screen_light_color_value,
    }


class WriteOrderTests(unittest.TestCase):
    """写入顺序是功能正确性的核心。

    FreeSync 排第一（开着会把设备锁在游戏模式），画面模式排第二，
    其余各项排在其后。
    """

    def test_freesync_is_written_before_picture_mode(self):
        """FreeSync 与 320Hz 会切 EDID / 牵动模式锁定，必须都排在画面模式之前。"""
        from mimonitor_toolbox import presets

        ids = [item.id for item in presets.PICTURE_ITEMS]
        self.assertEqual(ids[0], "freesync")
        self.assertEqual(ids[1], "mode_320")
        self.assertEqual(ids[2], "picture_mode")
        self.assertLess(ids.index("front_sight_index"), ids.index("mt_game_dynamic_ft"))
        self.assertLess(ids.index("mt_game_scope"), ids.index("mt_game_scope_night"))
        self.assertLess(ids.index("volume_music_speaker"), ids.index("media_muted"))

    def test_freesync_written_before_picture_mode_on_the_wire(self):
        from mimonitor_toolbox import presets

        adb = FakeAdb()
        presets.apply_preset(adb, full_values())
        fs_index = adb.calls.index(("jni_set", "g_video__freesync_switch", 0, 3, True))
        mode_index = adb.calls.index(("put", "picture_mode", "14", True))
        self.assertLess(fs_index, mode_index)

    def test_picture_mode_written_before_the_other_settings(self):
        """真机实测：写 picture_mode 会让设备重新应用该模式整套参数，
        所以参数必须写在模式之后，否则会被模式的默认值冲掉。

        FreeSync 是唯一例外 —— 它必须排在模式**之前**（见上一条测试）。
        """
        from mimonitor_toolbox import presets

        adb = FakeAdb()
        presets.apply_preset(adb, full_values())
        mode_index = adb.calls.index(("put", "picture_mode", "14", True))
        other_writes = [
            i for i, call in enumerate(adb.calls)
            if call[0] in ("put", "jni_set")
            and call[1] != "picture_mode"
            and "freesync" not in call[1]
            and "adaptive_sync" not in call[1]
            and "edid_version" not in call[1]
        ]
        self.assertTrue(other_writes)
        self.assertLess(mode_index, min(other_writes))

    def test_every_item_runs_when_both_conditions_are_met(self):
        """模式选 HDR、色温选自定义，两个条件项才都会执行。"""
        from mimonitor_toolbox import presets

        adb = FakeAdb()
        result = presets.apply_preset(adb, full_values(mode=15, color_temp=3))
        self.assertEqual(len(result.applied), len(presets.PICTURE_ITEMS))
        self.assertEqual(result.failed, [])
        self.assertEqual(result.skipped, [])

    def test_conditional_items_are_skipped_not_failed(self):
        """默认（标准模式 + 非自定义色温）下应恰好跳过两个条件项，且不算失败。"""
        from mimonitor_toolbox import presets

        adb = FakeAdb()
        result = presets.apply_preset(adb, full_values())
        self.assertEqual(sorted(name for name, _ in result.skipped),
                         ["HDR 色调映射", "色增益"])
        self.assertEqual(result.failed, [])
        self.assertEqual(len(result.applied), len(presets.PICTURE_ITEMS) - 2)


class ItemWriteSequenceTests(unittest.TestCase):
    """逐项复刻控件自身的写序列 —— 只写 settings 是不够的。"""

    def _calls_for(self, values):
        from mimonitor_toolbox import presets

        adb = FakeAdb()
        presets.apply_preset(adb, values)
        return adb.calls

    def test_backlight_writes_jni_then_refresh_then_both_settings(self):
        calls = self._calls_for(full_values())
        start = calls.index(("jni_set", "g_disp__disp_back_light", 52, 3, True))
        self.assertEqual(calls[start:start + 4], [
            ("jni_set", "g_disp__disp_back_light", 52, 3, True),
            ("refresh_pq", True),
            ("put", "picture_backlight", "52", True),
            ("put", "xiaomi_picture_backlight", "52", True),
        ])

    def test_light_sensor_uses_upd_1_and_no_refresh(self):
        """光感用 isUpdate=1（其余 JNI 写入用 3），且不跟 refresh_pq。"""
        calls = self._calls_for(full_values(light_sensor=1))
        start = calls.index(("jni_set", "g_video__light_sensor_switch", 1, 1, True))
        self.assertEqual(calls[start:start + 2], [
            ("jni_set", "g_video__light_sensor_switch", 1, 1, True),
            ("put", "tv_picture_light_sensor", "1", True),
        ])

    def test_plain_sliders_do_not_trigger_refresh(self):
        """黑色级别等纯 settings 项不该发 refresh_pq（与界面滑条一致）。"""
        from mimonitor_toolbox import presets

        adb = FakeAdb()
        # 只保留纯 settings 项所需的值，其余项故意缺值以便区分
        minimal = {
            "picture_contrast": 60,
        }
        for item in presets.PICTURE_ITEMS:
            if item.id != "contrast":
                continue
            item.apply(adb, minimal)
        self.assertEqual(adb.calls, [("put", "picture_contrast", "60", True)])

    def test_color_temp_maps_xiaomi_enum_to_mtk(self):
        """色温 settings 存小米枚举、JNI 存 MTK 枚举，必须映射。"""
        calls = self._calls_for(full_values(color_temp=2))
        self.assertIn(("jni_set", "g_video__clr_temp", 3, 3, True), calls)
        self.assertIn(("put", "picture_color_temperature", "3", True), calls)

    def test_hdr_tone_mapping_writes_both_enums_separately(self):
        """两个键存不同枚举：MTK 5 / UI 0，不能写同一份值。"""
        calls = self._calls_for(full_values(mode=15))
        self.assertIn(("hdr_tone_mapping", 5, 3, True), calls)
        self.assertIn(("put", "picture_hdr_tone_mapping", "5", True), calls)
        self.assertIn(("put", "settings_display_hdr_color_tone", "0", True), calls)

    def test_gamut_writes_both_settings_keys(self):
        calls = self._calls_for(full_values())
        self.assertIn(("jni_set", "g_video__vid_gamut_mapping_mode", 6, 3, True), calls)
        self.assertIn(("put", "tv_picture_advanced_video_color_space", "6", True), calls)
        self.assertIn(("put", "tv_picture_video_color_space", "6", True), calls)


class ConditionalItemTests(unittest.TestCase):
    """条件项不该盲目下发 —— 色增益依赖自定义色温，HDR 色调映射依赖 HDR 模式。"""

    def test_color_gains_skipped_when_color_temp_not_custom(self):
        from mimonitor_toolbox import presets

        adb = FakeAdb()
        result = presets.apply_preset(adb, full_values(color_temp=1))
        self.assertNotIn("色增益", result.applied)
        labels = [name for name, _ in result.skipped]
        self.assertIn("色增益", labels)
        self.assertFalse([c for c in adb.calls if c[0] == "jni_set_color_gains"])

    def test_color_gains_applied_when_color_temp_is_custom(self):
        from mimonitor_toolbox import presets

        adb = FakeAdb()
        result = presets.apply_preset(adb, full_values(color_temp=3))
        self.assertIn("色增益", result.applied)
        self.assertIn(("jni_set_color_gains", 1024, 1034, 1014, True), adb.calls)

    def test_color_gains_submitted_as_one_group(self):
        """三色必须成组提交 —— 分开写会让固件把没写的通道恢复成 1024。"""
        from mimonitor_toolbox import presets

        adb = FakeAdb()
        presets.apply_preset(adb, full_values(color_temp=3))
        self.assertEqual(len([c for c in adb.calls if c[0] == "jni_set_color_gains"]), 1)

    def test_hdr_tone_mapping_skipped_in_sdr_mode(self):
        from mimonitor_toolbox import presets

        adb = FakeAdb()
        result = presets.apply_preset(adb, full_values(mode=14))
        self.assertNotIn("HDR 色调映射", result.applied)
        self.assertFalse([c for c in adb.calls if c[0] == "hdr_tone_mapping"])

    def test_hdr_tone_mapping_applied_in_hdr_mode(self):
        from mimonitor_toolbox import presets

        adb = FakeAdb()
        result = presets.apply_preset(adb, full_values(mode=15))
        self.assertIn("HDR 色调映射", result.applied)

    def test_hdr_condition_uses_preset_mode_not_device_mode(self):
        """模式最先写，所以条件判断读的是预设自己的模式。"""
        from mimonitor_toolbox import presets

        values = full_values(mode=15)
        self.assertEqual(presets._needs_hdr_mode(values), (True, ""))
        values["picture_mode"] = 14
        self.assertFalse(presets._needs_hdr_mode(values)[0])


class FailureHandlingTests(unittest.TestCase):
    """产品决定：单项失败不中断，写完最后汇报哪几项失败。"""

    def test_failure_does_not_stop_later_items(self):
        from mimonitor_toolbox import presets

        adb = FakeAdb(fail_on={"put"})
        result = presets.apply_preset(adb, full_values())
        # put 全挂，但 jni_set 那些项仍应尝试执行
        self.assertTrue(result.failed)
        self.assertTrue([c for c in adb.calls if c[0] == "jni_set"])

    def test_failed_items_are_reported_by_label(self):
        from mimonitor_toolbox import presets

        adb = FakeAdb(fail_on={"refresh_pq"})
        result = presets.apply_preset(adb, full_values())
        labels = [name for name, _ in result.failed]
        self.assertIn("背光", labels)
        self.assertFalse(result.ok)
        self.assertIn("失败", result.summary())

    def test_missing_value_marks_item_failed_not_crash(self):
        from mimonitor_toolbox import presets

        values = full_values()
        del values["picture_contrast"]
        adb = FakeAdb()
        result = presets.apply_preset(adb, values)
        labels = [name for name, _ in result.failed]
        self.assertEqual(labels, ["对比度"])

    def test_on_item_callback_reports_each_outcome(self):
        from mimonitor_toolbox import presets

        seen = []
        adb = FakeAdb(fail_on={"refresh_pq"})
        presets.apply_preset(adb, full_values(), on_item=lambda item, state, info: seen.append((item.id, state)))
        states = dict(seen)
        self.assertEqual(states["picture_mode"], "applied")
        self.assertEqual(states["backlight"], "failed")
        self.assertEqual(states["color_gains"], "skipped")


class TimePeriodTests(unittest.TestCase):
    def test_parse_hhmm(self):
        from mimonitor_toolbox import presets

        self.assertEqual(presets.parse_hhmm("00:00"), 0)
        self.assertEqual(presets.parse_hhmm("09:30"), 570)
        self.assertEqual(presets.parse_hhmm("23:59"), 1439)
        for bad in ("9:30", "24:00", "09:60", "abc", "", None, "09-30"):
            self.assertIsNone(presets.parse_hhmm(bad), bad)

    def test_format_hhmm_roundtrip(self):
        from mimonitor_toolbox import presets

        for text in ("00:00", "07:05", "23:59"):
            self.assertEqual(presets.format_hhmm(presets.parse_hhmm(text)), text)

    def test_normal_period_boundaries_are_half_open(self):
        from mimonitor_toolbox import presets

        start, end = presets.parse_hhmm("08:00"), presets.parse_hhmm("10:00")
        self.assertFalse(presets.is_in_period(presets.parse_hhmm("07:59"), start, end))
        self.assertTrue(presets.is_in_period(presets.parse_hhmm("08:00"), start, end))
        self.assertTrue(presets.is_in_period(presets.parse_hhmm("09:59"), start, end))
        self.assertFalse(presets.is_in_period(presets.parse_hhmm("10:00"), start, end))

    def test_cross_midnight_period(self):
        from mimonitor_toolbox import presets

        start, end = presets.parse_hhmm("22:00"), presets.parse_hhmm("06:00")
        self.assertTrue(presets.is_in_period(presets.parse_hhmm("22:00"), start, end))
        self.assertTrue(presets.is_in_period(presets.parse_hhmm("23:59"), start, end))
        self.assertTrue(presets.is_in_period(presets.parse_hhmm("00:00"), start, end))
        self.assertTrue(presets.is_in_period(presets.parse_hhmm("05:59"), start, end))
        self.assertFalse(presets.is_in_period(presets.parse_hhmm("06:00"), start, end))
        self.assertFalse(presets.is_in_period(presets.parse_hhmm("12:00"), start, end))

    def test_equal_start_and_end_is_defensive_full_day(self):
        from mimonitor_toolbox import presets

        noon = presets.parse_hhmm("12:00")
        self.assertTrue(presets.is_in_period(noon, noon, noon))


class TaskSelectionTests(unittest.TestCase):
    def _task(self, tid, start, end, preset_id="p1"):
        return {"id": tid, "start": start, "end": end, "preset_id": preset_id}

    def test_valid_task_rejects_bad_fields(self):
        from mimonitor_toolbox import presets

        self.assertTrue(presets.valid_task(self._task("a", "08:00", "10:00")))
        self.assertFalse(presets.valid_task(self._task("a", "8:00", "10:00")))
        self.assertFalse(presets.valid_task(self._task("a", "08:00", "08:00")))
        self.assertFalse(presets.valid_task({"id": "a", "start": "08:00", "end": "10:00"}))
        self.assertFalse(presets.valid_task(None))

    def test_no_task_active_returns_none(self):
        from mimonitor_toolbox import presets

        tasks = [self._task("a", "08:00", "10:00")]
        self.assertIsNone(presets.find_active_task(tasks, presets.parse_hhmm("12:00")))

    def test_overlap_later_task_wins(self):
        """多个任务重叠时后者覆盖前者（用户已定）。"""
        from mimonitor_toolbox import presets

        tasks = [
            self._task("early", "08:00", "12:00", preset_id="A"),
            self._task("late", "10:00", "14:00", preset_id="B"),
        ]
        active = presets.find_active_task(tasks, presets.parse_hhmm("11:00"))
        self.assertEqual(active["preset_id"], "B")

    def test_invalid_tasks_are_ignored_not_fatal(self):
        from mimonitor_toolbox import presets

        tasks = [
            {"id": "broken", "start": "nope", "end": "10:00", "preset_id": "A"},
            self._task("good", "08:00", "12:00", preset_id="B"),
        ]
        active = presets.find_active_task(tasks, presets.parse_hhmm("09:00"))
        self.assertEqual(active["preset_id"], "B")

    def test_disabled_task_is_skipped(self):
        from mimonitor_toolbox import presets

        tasks = [
            self._task("off", "08:00", "12:00", preset_id="A"),
            self._task("on", "08:00", "12:00", preset_id="B"),
        ]
        tasks[0]["enabled"] = False
        active = presets.find_active_task(tasks, presets.parse_hhmm("09:00"))
        self.assertEqual(active["preset_id"], "B")
        tasks[1]["enabled"] = False
        self.assertIsNone(presets.find_active_task(tasks, presets.parse_hhmm("09:00")))


class ReadPipelineCoverageTests(unittest.TestCase):
    """预设采集的键必须都在页面读取管线里，否则快照会缺项。

    这条断言要 import device_features（依赖 PyQt6），所以放在方法内延迟 import，
    让本文件其余纯逻辑测试在没装 PyQt6 的环境也能跑。
    """

    def test_all_preset_keys_are_covered_by_picture_page_pipeline(self):
        from mimonitor_toolbox import presets
        from mimonitor_toolbox.device_features import DeviceFeaturesMixin

        class Probe(DeviceFeaturesMixin):
            pass

        probe = Probe()
        probe.initialize_device_features()
        page = probe._page_data_keys["picturePage"]
        covered = set(page["settings"]) | set(page["jni"])

        missing = [k for k in presets.PICTURE_PRESET_SETTINGS_KEYS if k not in covered]
        missing += [k for k in presets.PICTURE_PRESET_JNI_KEYS if k not in covered]
        self.assertEqual(missing, [])

    def test_preset_scenario_is_deliberately_excluded(self):
        """picture_preset_scenario 是设备推导的场景，不是用户可设项。"""
        from mimonitor_toolbox import presets

        self.assertNotIn("picture_preset_scenario", presets.PICTURE_PRESET_SETTINGS_KEYS)


class FreeSyncPresetTests(unittest.TestCase):
    """FreeSync 走 DP/USB-C 和 HDMI 时是不同的 MTK 键、不同的"开"值。"""

    def _apply(self, source, freesync):
        from mimonitor_toolbox import presets

        adb = FakeAdb(source=source)
        values = full_values(freesync=freesync)
        for item in presets.PICTURE_ITEMS:
            if item.id == "freesync":
                item.apply(adb, values)
        return adb.calls

    def test_hdmi_uses_freesync_switch_with_three_for_on(self):
        calls = self._apply("23", 1)
        self.assertIn(("jni_set", "g_video__freesync_switch", 3, 3, True), calls)
        self.assertIn(("refresh_pq", True), calls)

    def test_hdmi_off_writes_zero(self):
        calls = self._apply("23", 0)
        self.assertIn(("jni_set", "g_video__freesync_switch", 0, 3, True), calls)

    def test_hdmi_preset_preserves_320hz_when_edid_readable(self):
        from mimonitor_toolbox import presets

        class EdidAwareAdb(FakeAdb):
            def __init__(self, edid):
                super().__init__(source="23")
                self.edid = edid

            def jni_batch_get_or_single(self, keys, check=False):
                if "g_fusion_picture__hdmi_edid_version" in keys:
                    return {"g_fusion_picture__hdmi_edid_version": self.edid}
                return {}

        legacy_fs_on = full_values(freesync=1)
        legacy_fs_on.pop("mode_320")
        adb_on = EdidAwareAdb(edid=6)
        presets.PICTURE_ITEMS[0].apply(adb_on, legacy_fs_on)
        self.assertIn(("jni_set", "g_video__freesync_switch", 3, 3, True), adb_on.calls)
        self.assertIn(("jni_set", "g_fusion_picture__hdmi_edid_version", 5, 3, True), adb_on.calls)

        legacy_fs_off = full_values(freesync=0)
        legacy_fs_off.pop("mode_320")
        adb_off = EdidAwareAdb(edid=5)
        presets.PICTURE_ITEMS[0].apply(adb_off, legacy_fs_off)
        self.assertIn(("jni_set", "g_video__freesync_switch", 0, 3, True), adb_off.calls)
        self.assertIn(("jni_set", "g_fusion_picture__hdmi_edid_version", 6, 3, True), adb_off.calls)

    def test_dp_uses_adaptive_sync_with_one_for_on(self):
        calls = self._apply("29", 1)
        self.assertIn(("jni_set", "g_video__dp_adaptive_sync", 1, 3, True), calls)
        self.assertNotIn(("jni_set", "g_video__freesync_switch", 3, 3, True), calls)

    def test_usbc_behaves_like_dp(self):
        calls = self._apply("30", 0)
        self.assertIn(("jni_set", "g_video__dp_adaptive_sync", 0, 3, True), calls)

    def test_helpers_map_sources_and_on_values(self):
        from mimonitor_toolbox import presets

        self.assertEqual(presets.freesync_jni_key("29"), "g_video__dp_adaptive_sync")
        self.assertEqual(presets.freesync_jni_key("30"), "g_video__dp_adaptive_sync")
        self.assertEqual(presets.freesync_jni_key("23"), "g_video__freesync_switch")
        self.assertEqual(presets.freesync_jni_key(" 29 "), "g_video__dp_adaptive_sync")
        self.assertEqual(presets.freesync_on_value("g_video__freesync_switch"), 3)
        self.assertEqual(presets.freesync_on_value("g_video__dp_adaptive_sync"), 1)
        self.assertTrue(presets.freesync_is_on("g_video__freesync_switch", "3"))
        self.assertFalse(presets.freesync_is_on("g_video__freesync_switch", "0"))
        self.assertTrue(presets.freesync_is_on("g_video__dp_adaptive_sync", 1))
        self.assertFalse(presets.freesync_is_on("g_video__freesync_switch", None))

    def test_legacy_preset_without_freesync_is_skipped_not_failed(self):
        """早于本功能的预设没记 FreeSync —— 不能猜，保持现状并说明。"""
        from mimonitor_toolbox import presets

        values = full_values()
        del values["freesync"]
        adb = FakeAdb()
        result = presets.apply_preset(adb, values)

        labels = [name for name, _ in result.skipped]
        self.assertIn("FreeSync", labels)
        self.assertNotIn("FreeSync", result.applied)
        touched = [c for c in adb.calls if c[0] == "jni_set"
                   and ("freesync" in str(c[1]) or "adaptive_sync" in str(c[1]))]
        self.assertEqual(touched, [], "没记录 FreeSync 时不该去动它的键")


class SoundOutputPresetTests(unittest.TestCase):
    """声音输出纳入预设：支持应用、旧预设兼容跳过、异常值报错及摘要格式化。"""

    def test_sound_output_writes_mtk_and_persists_global_setting(self):
        from mimonitor_toolbox import core, presets

        adb = FakeAdb()
        result = presets.apply_preset(adb, full_values(sound_output=5))

        self.assertIn("声音输出", result.applied)
        self.assertEqual(result.failed, [])
        self.assertIn(("check_and_heal_jar",), adb.calls)
        self.assertIn(("set_sound_output", 5, True), adb.calls)
        self.assertIn(("put", core.SOUND_OUTPUT_SETTINGS_KEY, "5", True), adb.calls)
        self.assertLess(
            adb.calls.index(("set_sound_output", 5, True)),
            adb.calls.index(("put", core.SOUND_OUTPUT_SETTINGS_KEY, "5", True)),
        )

    def test_legacy_preset_without_sound_output_is_skipped_not_failed(self):
        from mimonitor_toolbox import core, presets

        values = full_values()
        del values[core.SOUND_OUTPUT_SETTINGS_KEY]
        adb = FakeAdb()
        result = presets.apply_preset(adb, values)

        self.assertIn("声音输出", [name for name, _ in result.skipped])
        self.assertNotIn("声音输出", result.applied)
        self.assertEqual(result.failed, [])
        self.assertFalse(any(c[0] == "set_sound_output" for c in adb.calls))

    def test_arc_compat_value_3_is_accepted_and_invalid_value_fails(self):
        from mimonitor_toolbox import presets

        adb_ok = FakeAdb()
        res_ok = presets.apply_preset(adb_ok, full_values(sound_output=3))
        self.assertIn("声音输出", res_ok.applied)
        self.assertIn(("set_sound_output", 3, True), adb_ok.calls)

        adb_bad = FakeAdb()
        res_bad = presets.apply_preset(adb_bad, full_values(sound_output=99))
        self.assertIn("声音输出", [name for name, _ in res_bad.failed])

    def test_preset_sound_output_label_formats_and_handles_legacy(self):
        from mimonitor_toolbox import core, presets

        self.assertEqual(
            presets.preset_sound_output_label({"values": {core.SOUND_OUTPUT_SETTINGS_KEY: 8}}),
            "HDMI(eARC)",
        )
        self.assertEqual(
            presets.preset_sound_output_label({core.SOUND_OUTPUT_SETTINGS_KEY: "3"}),
            "HDMI(eARC)",
        )
        self.assertIsNone(presets.preset_sound_output_label({"values": {"picture_mode": 14}}))


class MemcPresetTests(unittest.TestCase):
    """运动补偿纳入预设：普通/游戏模式分键写入、旧预设兼容跳过及范围校验。"""

    def test_normal_mode_writes_mjc_effect_and_save_key(self):
        from mimonitor_toolbox import core, presets

        adb = FakeAdb()
        result = presets.apply_preset(adb, full_values(mode=9, memc=2))
        self.assertIn("运动补偿", result.applied)
        self.assertEqual(result.failed, [])
        self.assertIn(("jni_set", core.MEMC_JNI_KEY, 2, 3, True), adb.calls)
        self.assertIn(("put", core.MEMC_SETTINGS_KEY, "2", True), adb.calls)
        self.assertIn(("put", core.MEMC_SAVE_KEY, "2", True), adb.calls)

    def test_game_modes_write_game_memc_keys(self):
        from mimonitor_toolbox import core, presets

        for mode in (10, 64, 13, 16):
            adb = FakeAdb()
            result = presets.apply_preset(adb, full_values(mode=mode, memc=3))
            self.assertIn("运动补偿", result.applied)
            self.assertIn(("jni_set", core.MEMC_GAME_JNI_KEY, 3, 3, True), adb.calls)
            self.assertIn(("put", core.MEMC_GAME_SETTINGS_KEY, "3", True), adb.calls)
            self.assertIn(("put", core.MEMC_GAME_PREF_KEY, "3", True), adb.calls)
            self.assertIn(("put", core.MEMC_SAVE_KEY, "3", True), adb.calls)

    def test_legacy_preset_without_memc_is_skipped_not_failed(self):
        from mimonitor_toolbox import core, presets

        values = full_values()
        del values[core.MEMC_SETTINGS_KEY]
        adb = FakeAdb()
        result = presets.apply_preset(adb, values)
        self.assertIn("运动补偿", [name for name, _ in result.skipped])
        self.assertNotIn("运动补偿", result.applied)
        self.assertEqual(result.failed, [])

    def test_memc_tolerates_custom_4_and_rejects_out_of_range(self):
        from mimonitor_toolbox import presets

        adb_ok = FakeAdb()
        res_ok = presets.apply_preset(adb_ok, full_values(mode=9, memc=4))
        self.assertIn("运动补偿", res_ok.applied)

        adb_bad = FakeAdb()
        res_bad = presets.apply_preset(adb_bad, full_values(mode=9, memc=5))
        self.assertIn("运动补偿", [name for name, _ in res_bad.failed])


class TrayPresetConfigTests(unittest.TestCase):
    """托盘预设列表规范化、4 项上限与菜单展示顺序。"""

    def test_normalize_deduplicates_filters_invalid_and_caps_at_limit(self):
        from mimonitor_toolbox import presets

        all_presets = [
            {"id": f"p{i}", "name": f"预设{i}", "values": {}} for i in range(1, 7)
        ]
        raw = [
            "p2",
            "missing",
            "p2",
            presets.BASELINE_PRESET_ID,
            "p1",
            "p3",
            "p4",
        ]
        normalized = presets.normalize_tray_preset_ids(raw, all_presets)
        self.assertEqual(
            normalized,
            ["p2", presets.BASELINE_PRESET_ID, "p1", "p3"],
        )

    def test_can_enable_and_menu_order_put_baseline_first(self):
        from mimonitor_toolbox import presets

        all_presets = [
            {"id": f"p{i}", "name": f"预设{i}", "values": {}} for i in range(1, 6)
        ]
        tray_ids = ["p3", "p1", "p2", presets.BASELINE_PRESET_ID]
        self.assertFalse(presets.can_enable_tray_preset("p4", tray_ids, all_presets))
        self.assertFalse(presets.can_enable_tray_preset("missing", tray_ids, all_presets))
        self.assertTrue(presets.can_enable_tray_preset("p1", tray_ids, all_presets))
        self.assertEqual(
            [item["id"] for item in presets.tray_presets_for_menu(tray_ids, all_presets)],
            [presets.BASELINE_PRESET_ID, "p1", "p2", "p3"],
        )


class Mode320PresetTests(unittest.TestCase):
    """320Hz 竞技模式纳入预设：HDMI 联动 FreeSync、DP/USB-C 写 dp_edid_version。"""

    def test_hdmi_simultaneous_320_and_freesync_writes_edid_5_in_one_step(self):
        from mimonitor_toolbox import presets

        class StatefulHdmiAdb(FakeAdb):
            def __init__(self):
                super().__init__(source="23")
                self.edid = 4
                self.fs = 0

            def jni_batch_get_or_single(self, keys, check=False):
                out = {}
                if "g_fusion_picture__hdmi_edid_version" in keys:
                    out["g_fusion_picture__hdmi_edid_version"] = self.edid
                if "g_video__freesync_switch" in keys:
                    out["g_video__freesync_switch"] = self.fs
                return out

            def jni_set(self, key, val, upd=3, check=False):
                super().jni_set(key, val, upd=upd, check=check)
                if key == "g_fusion_picture__hdmi_edid_version":
                    self.edid = val
                elif key == "g_video__freesync_switch":
                    self.fs = val

        adb = StatefulHdmiAdb()
        result = presets.apply_preset(adb, full_values(mode=10, freesync=1, mode_320=1))
        self.assertIn("FreeSync", result.applied)
        self.assertIn("320Hz 竞技模式", result.applied)
        edid_writes = [c for c in adb.calls if c[0] == "jni_set" and c[1] == "g_fusion_picture__hdmi_edid_version"]
        self.assertEqual(edid_writes, [("jni_set", "g_fusion_picture__hdmi_edid_version", 5, 3, True)])

    def test_mode_320_only_preserves_existing_freesync_on_hdmi(self):
        from mimonitor_toolbox import presets

        class EdidAdb(FakeAdb):
            def jni_batch_get_or_single(self, keys, check=False):
                return {
                    "g_fusion_picture__hdmi_edid_version": 2,
                    "g_video__freesync_switch": 3,
                }

        values = full_values(mode_320=1)
        values.pop("freesync")
        adb = EdidAdb(source="23")
        result = presets.apply_preset(adb, values)
        self.assertIn("320Hz 竞技模式", result.applied)
        self.assertIn("FreeSync", [name for name, _ in result.skipped])
        self.assertIn(("jni_set", "g_fusion_picture__hdmi_edid_version", 5, 3, True), adb.calls)

    def test_dp_uses_dp_edid_version_and_invalid_value_fails(self):
        from mimonitor_toolbox import presets

        adb = FakeAdb(source="29")
        res = presets.apply_preset(adb, full_values(mode_320=1))
        self.assertIn("320Hz 竞技模式", res.applied)
        self.assertIn(("jni_set", "g_fusion_picture__dp_edid_version", 3, 3, True), adb.calls)

        adb_bad = FakeAdb(source="29")
        res_bad = presets.apply_preset(adb_bad, full_values(mode_320=99))
        self.assertIn("320Hz 竞技模式", [name for name, _ in res_bad.failed])


class GameFeatureAndMonitorMenuPresetTests(unittest.TestCase):
    """游戏页覆盖层（含依赖/模式守护与非游戏模式清零）及显示器菜单工具预设测试。"""

    def test_game_overlays_apply_in_game_mode_with_dependencies(self):
        from mimonitor_toolbox import presets

        adb = FakeAdb()
        result = presets.apply_preset(
            adb,
            full_values(
                mode=10,
                front_sight_index=3,
                mt_game_dynamic_ft=1,
                mt_game_scope=5,
                mt_game_scope_night=1,
                monitor_menu_fps_counter=2,
                monitor_menu_stopwatch=1,
                monitor_menu_timer=300,
            ),
        )
        for label in ("准星", "动态准星", "狙击镜", "狙击镜夜视", "FPS 计数器", "秒表", "定时器"):
            self.assertIn(label, result.applied)
        self.assertIn(("put", "front_sight_index", "3", True), adb.calls)
        self.assertIn(("put", "mt_game_dynamic_ft", "1", True), adb.calls)
        self.assertIn(("put", "mt_game_scope", "5", True), adb.calls)
        self.assertIn(("put", "mt_game_scope_night", "1", True), adb.calls)
        self.assertIn(("put", "monitor_menu_fps_counter", "2", True), adb.calls)
        self.assertIn(("put", "monitor_menu_stopwatch", "1", True), adb.calls)
        self.assertIn(("put", "monitor_menu_timer", "300", True), adb.calls)

    def test_non_game_mode_skips_nonzero_overlays_but_clears_zero_and_runs_menu_tools(self):
        from mimonitor_toolbox import presets

        adb = FakeAdb()
        result = presets.apply_preset(
            adb,
            full_values(
                mode=14,
                front_sight_index=2,
                mt_game_dynamic_ft=1,
                mt_game_scope=0,
                mt_game_scope_night=0,
                monitor_menu_fps_counter=1,
            ),
        )
        skipped = dict(result.skipped)
        self.assertIn("准星", skipped)
        self.assertIn("动态准星", skipped)
        self.assertIn("狙击镜", result.applied)
        self.assertIn("狙击镜夜视", result.applied)
        self.assertIn("FPS 计数器", result.applied)
        self.assertIn(("put", "mt_game_scope", "0", True), adb.calls)
        self.assertIn(("put", "monitor_menu_fps_counter", "1", True), adb.calls)
        self.assertNotIn(("put", "front_sight_index", "2", True), adb.calls)

    def test_dependent_game_overlay_skipped_when_parent_off_in_game_mode(self):
        from mimonitor_toolbox import presets

        adb = FakeAdb()
        result = presets.apply_preset(
            adb,
            full_values(
                mode=10,
                front_sight_index=0,
                mt_game_dynamic_ft=1,
                mt_game_scope=0,
                mt_game_scope_night=1,
            ),
        )
        skipped = dict(result.skipped)
        self.assertIn("动态准星", skipped)
        self.assertIn("狙击镜夜视", skipped)

    def test_invalid_game_or_menu_value_reports_failure(self):
        from mimonitor_toolbox import presets

        adb = FakeAdb()
        result = presets.apply_preset(adb, full_values(mode=14, monitor_menu_timer=45))
        self.assertIn("定时器", [name for name, _ in result.failed])


class AudioAndScreenLightPresetTests(unittest.TestCase):
    """音量/静音排序、校验及屏幕灯五种模式预设下发测试。"""

    def test_volume_written_before_mute_without_osd_ui(self):
        from mimonitor_toolbox import presets

        adb = FakeAdb()
        result = presets.apply_preset(adb, full_values(volume_music_speaker=35, media_muted=1))
        self.assertIn("音量", result.applied)
        self.assertIn("静音", result.applied)
        vol_call = ("set_media_volume", 35, False, False, True)
        mute_call = ("set_media_muted", True, False, True)
        self.assertIn(vol_call, adb.calls)
        self.assertIn(mute_call, adb.calls)
        self.assertLess(adb.calls.index(vol_call), adb.calls.index(mute_call))

    def test_screen_light_modes_write_settings_and_colorful_led(self):
        from mimonitor_toolbox import presets

        cases = [
            (0, 7, 2, 1, ("colorful_led", "lighting", 7, 2, True)),
            (1, 7, 2, 1, ("colorful_led", "ambient", True)),
            (2, 11, 0, 3, ("colorful_led", "solid", 11, 3, True)),
            (3, 7, 2, 1, ("colorful_led", "cycle", True)),
            (4, 9, 1, 0, ("colorful_led", "off", True)),
        ]
        for mode, illum, temp, color_val, expected_led in cases:
            adb = FakeAdb()
            result = presets.apply_preset(
                adb,
                full_values(
                    screen_light_mode=mode,
                    screen_light_illumination=illum,
                    screen_light_color_temp=temp,
                    screen_light_color_value=color_val,
                ),
            )
            self.assertIn("屏幕灯", result.applied)
            self.assertIn(("put", "atmosphere_light_switcher_pm2", str(mode), True), adb.calls)
            self.assertIn(expected_led, adb.calls)

    def test_invalid_audio_or_light_values_fail(self):
        from mimonitor_toolbox import presets

        adb = FakeAdb()
        result = presets.apply_preset(
            adb,
            full_values(volume_music_speaker=120, media_muted=2, screen_light_mode=9),
        )
        failed = {name for name, _ in result.failed}
        self.assertEqual(failed, {"音量", "静音", "屏幕灯"})


class PresetOptionsGroupTests(unittest.TestCase):
    """预设大项「选项」筛选：默认全开、未选大项裁剪与跳过、picture 关闭时不报缺项。"""

    def test_normalize_and_filter_respects_enabled_groups(self):
        from mimonitor_toolbox import presets

        self.assertEqual(
            [gid for gid, _, _ in presets.PRESET_OPTION_GROUPS],
            ["picture", "display_sync", "game_tools", "screen_light", "audio"],
        )
        self.assertEqual(
            dict((gid, lbl) for gid, lbl, _ in presets.PRESET_OPTION_GROUPS)["screen_light"],
            "屏幕灯",
        )
        self.assertTrue(all(presets.normalize_preset_options(None).values()))

        vals = full_values(freesync=1, mode_320=1, front_sight_index=2, screen_light_mode=2, volume_music_speaker=30)
        opts = {"picture": False, "display_sync": True, "game_tools": False, "screen_light": True, "audio": False}
        filtered = presets.filter_values_by_preset_options(vals, opts)
        self.assertIn("freesync", filtered)
        self.assertIn("mode_320", filtered)
        self.assertIn("atmosphere_light_switcher_pm2", filtered)
        self.assertNotIn("picture_mode", filtered)
        self.assertNotIn("front_sight_index", filtered)
        self.assertNotIn("volume_music_speaker", filtered)
        self.assertEqual(presets.missing_keys(filtered, options=opts), [])

    def test_apply_preset_skips_unchecked_groups_without_failing(self):
        from mimonitor_toolbox import presets

        opts = {"picture": False, "display_sync": True, "game_tools": False, "screen_light": True, "audio": False}
        filtered = presets.filter_values_by_preset_options(
            full_values(freesync=1, mode_320=1, screen_light_mode=2),
            opts,
        )
        adb = FakeAdb(source="29")
        result = presets.apply_preset(adb, filtered, options=opts)
        self.assertEqual(result.failed, [])
        self.assertEqual(set(result.applied), {"FreeSync", "320Hz 竞技模式", "屏幕灯"})
        self.assertTrue(any("未启用「画面参数」" in reason for _, reason in result.skipped))
        self.assertFalse(any(c[0] == "put" and c[1] == "picture_mode" for c in adb.calls))
        self.assertFalse(any(c[0] == "set_media_volume" for c in adb.calls))

    def test_apply_preset_wraps_in_batch_writes_when_daemon_mode_enabled(self):
        from contextlib import contextmanager
        from mimonitor_toolbox import presets

        class DaemonFakeAdb(FakeAdb):
            def __init__(self):
                super().__init__(source="29")
                self.batch_events = []

            def is_daemon_mode(self):
                return True

            @contextmanager
            def batch_writes(self, prefetch_settings=(), prefetch_jni=()):
                self.batch_events.append(("enter", tuple(prefetch_settings), tuple(prefetch_jni)))
                try:
                    yield
                finally:
                    self.batch_events.append(("exit", len(self.calls)))

        adb = DaemonFakeAdb()
        result = presets.apply_preset(adb, full_values(freesync=1, mode_320=1))
        self.assertEqual(result.failed, [])
        self.assertEqual(len(adb.batch_events), 2)
        self.assertEqual(adb.batch_events[0][0], "enter")
        self.assertEqual(adb.batch_events[1][0], "exit")
        self.assertGreater(adb.batch_events[1][1], 0)

    def test_apply_preset_skips_batch_writes_in_adb_mode(self):
        from mimonitor_toolbox import presets

        class AdbOnlyFakeAdb(FakeAdb):
            def is_daemon_mode(self):
                return False

            def batch_writes(self, *args, **kwargs):
                raise AssertionError("兼容模式下不应调用 batch_writes")

        adb = AdbOnlyFakeAdb(source="29")
        result = presets.apply_preset(adb, full_values(freesync=0, mode_320=0))
        self.assertEqual(result.failed, [])
        self.assertGreater(len(adb.calls), 0)

    def test_game_feature_condition_checks_live_mode_when_picture_group_disabled(self):
        from mimonitor_toolbox import presets

        class LiveModeAdb(FakeAdb):
            def __init__(self, live_mode):
                super().__init__(source="23")
                self.live_mode = live_mode

            def get(self, key, check=False):
                if key == "picture_mode":
                    return str(self.live_mode)
                return super().get(key, check=check)

        vals = full_values(mode=10, front_sight_index=3, mt_game_scope=0)
        opts = {"picture": False, "display_sync": False, "game_tools": True, "screen_light": False, "audio": False}

        adb_std = LiveModeAdb(live_mode=14)
        res_std = presets.apply_preset(adb_std, vals, options=opts)
        self.assertIn("准星", [name for name, _ in res_std.skipped])
        self.assertNotIn(("put", "front_sight_index", "3", True), adb_std.calls)
        self.assertIn(("put", "mt_game_scope", "0", True), adb_std.calls)

        adb_game = LiveModeAdb(live_mode=25)
        res_game = presets.apply_preset(adb_game, vals, options=opts)
        self.assertIn("准星", res_game.applied)
        self.assertIn(("put", "front_sight_index", "3", True), adb_game.calls)

    def test_screen_light_handles_empty_and_null_strings_and_mode320_missing_edid(self):
        from mimonitor_toolbox import core, presets

        adb = FakeAdb(source="23")
        vals = full_values()
        vals["atmosphere_light_switcher_pm2"] = 4
        vals["atmosphere_light_illumination"] = ""
        vals["atmosphere_light_color_temp"] = "null"
        vals["atmosphere_light_color_value"] = "none"
        res = presets.apply_preset(adb, vals)
        self.assertIn("屏幕灯", res.applied)
        self.assertIn(
            ("put", "atmosphere_light_illumination",
             str(core.SCREEN_LIGHT_DEFAULTS["atmosphere_light_illumination"]), True),
            adb.calls,
        )

        # mode_320 without freesync and with missing HDMI EDID/FreeSync JNI must fail safely
        class MissingEdidAdb(FakeAdb):
            def jni_batch_get_or_single(self, keys, check=False):
                return {}

        vals_no_fs = full_values(mode_320=1)
        vals_no_fs.pop("freesync")
        adb_missing = MissingEdidAdb(source="23")
        res_missing = presets.apply_preset(adb_missing, vals_no_fs)
        self.assertIn("320Hz 竞技模式", [name for name, _ in res_missing.failed])
        self.assertFalse(
            any(c[0] == "jni_set" and c[1] == "g_fusion_picture__hdmi_edid_version" for c in adb_missing.calls)
        )

    def test_apply_preset_condition_exception_notifies_on_item_and_deduplicates_hdmi_reads(self):
        from unittest import mock
        from mimonitor_toolbox import presets

        class CountingHdmiAdb(FakeAdb):
            def __init__(self):
                super().__init__(source="23")
                self.source_gets = 0
                self.edid_reads = 0

            def get(self, key, check=False):
                if key == "mitv.tvplayer.hdmi.last.source":
                    self.source_gets += 1
                return super().get(key, check=check)

            def jni_batch_get_or_single(self, keys, check=False):
                self.edid_reads += 1
                return {
                    "g_fusion_picture__hdmi_edid_version": "2",
                    "g_video__freesync_switch": "0",
                }

        adb = CountingHdmiAdb()
        res = presets.apply_preset(adb, full_values(freesync=1, mode_320=1))
        self.assertEqual(res.failed, [])
        self.assertEqual(adb.source_gets, 1)
        self.assertEqual(adb.edid_reads, 1)

        events = []
        broken_item = presets.PictureItem("broken", "坏条件项", lambda *_a: None, lambda _v: 1 / 0)
        with mock.patch.object(presets, "PICTURE_ITEMS", (broken_item,)):
            res_err = presets.apply_preset(
                FakeAdb(), full_values(),
                on_item=lambda item, state, reason: events.append((item.id, state, reason)),
            )
        self.assertEqual(len(res_err.skipped), 1)
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0][0], "broken")
        self.assertEqual(events[0][1], "skipped")
        self.assertIn("条件判断失败", events[0][2])

        for item in presets.PICTURE_ITEMS:
            self.assertEqual(presets.item_option_group(item.id), item.group)


class HdrPresetRoutingTests(unittest.TestCase):
    """Issue #45（Route A）：预设 SDR/HDR 模式路由与 apply_preset 兼容行为。"""

    def test_resolve_preset_picture_mode_handles_group_mapping_and_sdr_restore(self):
        from mimonitor_toolbox import core, presets

        self.assertFalse(hasattr(core, "HDR_BINDABLE_PICTURE_MODES"))
        self.assertFalse(hasattr(presets, "HDR_BINDABLE_PICTURE_MODES"))
        self.assertFalse(hasattr(presets, "normalize_preset_hdr_picture_mode"))

        # 缺失或非法 picture_mode 返回 None
        for bad_vals in (None, {}, {"picture_mode": None}, {"picture_mode": True},
                         {"picture_mode": 14.0}, {"picture_mode": "invalid"}):
            self.assertIsNone(presets.resolve_preset_picture_mode(bad_vals, is_hdr=True))
            self.assertIsNone(presets.resolve_preset_picture_mode(bad_vals, is_hdr=False))

        # HDR 下按主模式组映射（14/69/73->18, 10/64/68->16, 9->17），支持字符串数字；
        # 已为 HDR/Dolby 场景（含子类型 25/30）或未知模式原样保留
        for sdr_mode, hdr_mode in (
            (14, 18), ("14", 18), (69, 18), (73, 18),
            (10, 16), (" 10 ", 16), (64, 16), (68, 16),
            (9, 17), ("9", 17),
        ):
            self.assertEqual(
                presets.resolve_preset_picture_mode({"picture_mode": sdr_mode}, is_hdr=True),
                hdr_mode,
            )
        for existing_hdr in (15, 18, 30, 16, 25, 17, 13, 61):
            self.assertEqual(
                presets.resolve_preset_picture_mode({"picture_mode": existing_hdr}, is_hdr=True),
                existing_hdr,
            )
        self.assertEqual(
            presets.resolve_preset_picture_mode({"picture_mode": 999}, is_hdr=True),
            999,
        )

        # SDR 下保留原 SDR 主模式与子模式；已存 HDR 模式及子类型映射回 SDR 主模式
        for sdr_mode in (14, 69, 73, 10, 64, 68, 9):
            self.assertEqual(
                presets.resolve_preset_picture_mode({"picture_mode": sdr_mode}, is_hdr=False),
                sdr_mode,
            )
        for stored_hdr, sdr_primary in ((18, 14), (30, 14), (16, 10), (25, 10), (17, 9), (13, 10)):
            self.assertEqual(
                presets.resolve_preset_picture_mode({"picture_mode": stored_hdr}, is_hdr=False),
                sdr_primary,
            )
        # 未归属任何主模式组的 HDR/Dolby 场景原样返回
        self.assertEqual(
            presets.resolve_preset_picture_mode({"picture_mode": 61}, is_hdr=False),
            61,
        )

    def test_apply_preset_routes_picture_mode_in_hdr_without_mutating_caller_values(self):
        from mimonitor_toolbox import core, presets

        # 1) SDR 标准预设（14）在 HDR 下应用 -> 自动路由为 18，启用 HDR 色调映射，不改 caller values
        values_std = full_values(mode=14)
        snapshot_before = dict(values_std)
        adb_hdr = FakeAdb()
        res_hdr = presets.apply_preset(adb_hdr, values_std, is_hdr=True)
        self.assertEqual(res_hdr.failed, [])
        self.assertIn(("put", "picture_mode", "18", True), adb_hdr.calls)
        self.assertNotIn(("put", "picture_mode", "14", True), adb_hdr.calls)
        self.assertIn("HDR 色调映射", res_hdr.applied)
        self.assertIn(("hdr_tone_mapping", 5, 3, True), adb_hdr.calls)
        self.assertEqual(values_std, snapshot_before, "apply_preset 不得修改调用方传入的 values 字典")

        # 2) SDR 游戏预设（10）在 HDR 下应用 -> 自动路由为 16（HDR 游戏），游戏 MEMC 与准星按 16 生效
        values_game = full_values(mode=10, memc=2, front_sight_index=3)
        adb_game = FakeAdb()
        res_game = presets.apply_preset(adb_game, values_game, is_hdr=True)
        self.assertEqual(res_game.failed, [])
        self.assertIn(("put", "picture_mode", "16", True), adb_game.calls)
        self.assertIn("HDR 色调映射", res_game.applied)
        self.assertIn(("jni_set", core.MEMC_GAME_JNI_KEY, 2, 3, True), adb_game.calls)
        self.assertIn(("put", "front_sight_index", "3", True), adb_game.calls)
        self.assertEqual(values_game["picture_mode"], 10)

        # 3) SDR 电影预设（9）在 HDR 下应用 -> 自动路由为 17（HDR 电影），启用 HDR 色调映射
        values_movie = full_values(mode=9)
        adb_movie = FakeAdb()
        res_movie = presets.apply_preset(adb_movie, values_movie, is_hdr=True)
        self.assertEqual(res_movie.failed, [])
        self.assertIn(("put", "picture_mode", "17", True), adb_movie.calls)
        self.assertIn("HDR 色调映射", res_movie.applied)
        self.assertEqual(values_movie["picture_mode"], 9)

        # 4) HDR 预设（18/16/17）在 SDR 下应用 -> 自动路由回 SDR 主模式（14/10/9），跳过 HDR 色调映射
        for hdr_mode, expected_sdr in ((18, 14), (16, 10), (17, 9)):
            values_hdr = full_values(mode=hdr_mode)
            adb_sdr = FakeAdb()
            res_sdr = presets.apply_preset(adb_sdr, values_hdr, is_hdr=False)
            self.assertEqual(res_sdr.failed, [])
            self.assertIn(("put", "picture_mode", str(expected_sdr), True), adb_sdr.calls)
            self.assertNotIn("HDR 色调映射", res_sdr.applied)
            self.assertEqual(values_hdr["picture_mode"], hdr_mode)

        # 5) is_hdr=None（默认）保持原有直写行为不做路由
        adb_raw = FakeAdb()
        res_raw = presets.apply_preset(adb_raw, full_values(mode=18))
        self.assertEqual(res_raw.failed, [])
        self.assertIn(("put", "picture_mode", "18", True), adb_raw.calls)

        # 6) 未启用 picture 大项时，即使传了 is_hdr=True 也不写 picture_mode
        opts = {"picture": False, "display_sync": False, "game_tools": False, "screen_light": False, "audio": True}
        adb_no_pic = FakeAdb()
        res_no_pic = presets.apply_preset(
            adb_no_pic, full_values(mode=14), options=opts, is_hdr=True
        )
        self.assertEqual(res_no_pic.failed, [])
        self.assertFalse(any(c[0] == "put" and c[1] == "picture_mode" for c in adb_no_pic.calls))


class DualSlotPresetTests(unittest.TestCase):
    """双槽预设（SDR `values` + HDR `hdr_values` + 非画面共享项）工具函数与组合应用测试。"""

    def test_is_picture_setting_key_and_split_preset_values(self):
        from mimonitor_toolbox import core, presets

        for pic_key in (
            "picture_mode",
            "picture_backlight",
            "xiaomi_picture_backlight",
            "picture_local_dimming",
            "tv_picture_video_local_dimming",
            "picture_hdr_tone_mapping",
            "settings_display_hdr_color_tone",
            core.MEMC_SETTINGS_KEY,
        ):
            self.assertTrue(presets.is_picture_setting_key(pic_key), pic_key)

        for shared_key in (
            "freesync",
            "mode_320",
            "front_sight_index",
            "mt_game_scope",
            "monitor_menu_fps_counter",
            "atmosphere_light_switcher_pm2",
            "volume_music_speaker",
            "media_muted",
            core.SOUND_OUTPUT_SETTINGS_KEY,
        ):
            self.assertFalse(presets.is_picture_setting_key(shared_key), shared_key)

        self.assertEqual(presets.split_preset_values(None), ({}, {}))
        self.assertEqual(presets.split_preset_values("bad"), ({}, {}))

        pic, shared = presets.split_preset_values(full_values(mode=14, freesync=1, volume_music_speaker=42))
        self.assertIn("picture_mode", pic)
        self.assertIn("picture_backlight", pic)
        self.assertNotIn("freesync", pic)
        self.assertNotIn("volume_music_speaker", pic)
        self.assertEqual(shared["freesync"], 1)
        self.assertEqual(shared["volume_music_speaker"], 42)
        self.assertNotIn("picture_mode", shared)
        self.assertEqual(set(pic) | set(shared), set(full_values()))
        self.assertEqual(set(pic) & set(shared), set())

    def test_filter_hdr_picture_values_and_slot_summary_respect_options(self):
        from mimonitor_toolbox import presets

        mixed_hdr = {
            "picture_mode": 18,
            "picture_backlight": 95,
            "volume_music_speaker": 30,
            "freesync": 1,
        }
        self.assertEqual(
            presets.filter_hdr_picture_values(mixed_hdr),
            {"picture_mode": 18, "picture_backlight": 95},
        )
        self.assertEqual(
            presets.filter_hdr_picture_values(mixed_hdr, {"picture": False, "audio": True}),
            {},
        )
        self.assertEqual(presets.filter_hdr_picture_values(None), {})

        self.assertEqual(presets.preset_picture_slot_summary(None), (False, False))
        self.assertEqual(
            presets.preset_picture_slot_summary({"values": {"picture_mode": 14}}),
            (True, False),
        )
        self.assertEqual(
            presets.preset_picture_slot_summary({
                "values": {"volume_music_speaker": 40},
                "hdr_values": {"picture_mode": 16, "picture_backlight": 100},
            }),
            (False, True),
        )
        self.assertEqual(
            presets.preset_picture_slot_summary({
                "values": {"picture_mode": 14, "volume_music_speaker": 40},
                "hdr_values": {"picture_mode": 18, "picture_backlight": 95},
            }),
            (True, True),
        )
        self.assertEqual(
            presets.preset_picture_slot_summary({
                "options": {"picture": False, "audio": True},
                "values": {"picture_mode": 14, "volume_music_speaker": 40},
                "hdr_values": {"picture_mode": 18, "picture_backlight": 95},
            }),
            (False, False),
        )

    def test_compose_preset_values_and_apply_for_sdr_only_hdr_only_and_dual_slot(self):
        from mimonitor_toolbox import presets

        self.assertEqual(presets.compose_preset_values(None, is_hdr=False), {})

        # 1) 仅 SDR 预设（无 hdr_values）：SDR 返回完整 values；HDR 对称地仅路由 picture_mode + 共享项，
        #    绝不把 SDR 背光/控光灌进 HDR，且 apply_preset 干净跳过其它画面项不报失败。
        for sdr_mode, expected_hdr_mode in ((14, 18), (10, 16), (9, 17)):
            with self.subTest(sdr_mode=sdr_mode, expected_hdr=expected_hdr_mode):
                sdr_vals = full_values(mode=sdr_mode, volume_music_speaker=35, screen_light_mode=2)
                sdr_vals["picture_backlight"] = 42
                sdr_vals["xiaomi_picture_backlight"] = 42
                sdr_vals["picture_local_dimming"] = 1
                sdr_only = {"values": sdr_vals}

                composed_sdr = presets.compose_preset_values(sdr_only, is_hdr=False)
                self.assertEqual(composed_sdr, sdr_vals)

                composed_hdr = presets.compose_preset_values(sdr_only, is_hdr=True)
                self.assertEqual(composed_hdr["picture_mode"], expected_hdr_mode)
                self.assertEqual(composed_hdr["volume_music_speaker"], 35)
                self.assertEqual(composed_hdr["atmosphere_light_switcher_pm2"], 2)
                self.assertNotIn("picture_backlight", composed_hdr)
                self.assertNotIn("xiaomi_picture_backlight", composed_hdr)
                self.assertNotIn("picture_local_dimming", composed_hdr)
                self.assertNotIn("picture_contrast", composed_hdr)

                adb_sdr_in_hdr = FakeAdb()
                res_sdr_in_hdr = presets.apply_preset(adb_sdr_in_hdr, composed_hdr, is_hdr=True)
                self.assertEqual(res_sdr_in_hdr.failed, [])
                self.assertIn("画面模式", res_sdr_in_hdr.applied)
                self.assertIn("音量", res_sdr_in_hdr.applied)
                self.assertIn("背光", [name for name, _ in res_sdr_in_hdr.skipped])
                self.assertIn(("put", "picture_mode", str(expected_hdr_mode), True), adb_sdr_in_hdr.calls)
                self.assertFalse(
                    any(c[0] == "jni_set" and c[1] == "g_disp__disp_back_light" for c in adb_sdr_in_hdr.calls)
                )
                self.assertFalse(
                    any(c[0] == "put" and c[1] == "picture_local_dimming" for c in adb_sdr_in_hdr.calls)
                )

        # 1b) 仅 SDR 预设但缺少 picture_mode 时，HDR 组合只返回共享项
        sdr_no_mode = {"values": {"picture_backlight": 40, "volume_music_speaker": 28}}
        self.assertEqual(
            presets.compose_preset_values(sdr_no_mode, is_hdr=True),
            {"volume_music_speaker": 28},
        )

        # 2) 仅 HDR 预设（values 仅含共享项，hdr_values 含 HDR 画面）：
        #    HDR 下应用 hdr_values + shared；回 SDR 仅路由 picture_mode (18->14 / 16->10 / 17->9)，
        #    绝不把 HDR 背光/控光灌进 SDR，且 apply_preset 干净跳过其它画面项不报失败。
        for hdr_mode, expected_sdr_mode in ((18, 14), (16, 10), (17, 9)):
            with self.subTest(hdr_mode=hdr_mode, expected_sdr=expected_sdr_mode):
                hdr_pic, shared_vals = presets.split_preset_values(
                    full_values(mode=hdr_mode, volume_music_speaker=45, screen_light_mode=2)
                )
                hdr_pic["picture_backlight"] = 100
                hdr_pic["xiaomi_picture_backlight"] = 100
                hdr_pic["picture_local_dimming"] = 3
                hdr_only = {"values": shared_vals, "hdr_values": hdr_pic}

                in_hdr = presets.compose_preset_values(hdr_only, is_hdr=True)
                self.assertEqual(in_hdr["picture_mode"], hdr_mode)
                self.assertEqual(in_hdr["picture_backlight"], 100)
                self.assertEqual(in_hdr["volume_music_speaker"], 45)

                in_sdr = presets.compose_preset_values(hdr_only, is_hdr=False)
                self.assertEqual(in_sdr["picture_mode"], expected_sdr_mode)
                self.assertEqual(in_sdr["volume_music_speaker"], 45)
                self.assertEqual(in_sdr["atmosphere_light_switcher_pm2"], 2)
                self.assertNotIn("picture_backlight", in_sdr)
                self.assertNotIn("picture_local_dimming", in_sdr)
                self.assertNotIn("picture_contrast", in_sdr)

                adb_sdr = FakeAdb()
                res_sdr = presets.apply_preset(adb_sdr, in_sdr, is_hdr=False)
                self.assertEqual(res_sdr.failed, [])
                self.assertIn("画面模式", res_sdr.applied)
                self.assertIn("音量", res_sdr.applied)
                self.assertIn("背光", [name for name, _ in res_sdr.skipped])
                self.assertIn(("put", "picture_mode", str(expected_sdr_mode), True), adb_sdr.calls)
                self.assertFalse(
                    any(c[0] == "jni_set" and c[1] == "g_disp__disp_back_light" for c in adb_sdr.calls)
                )
                self.assertFalse(
                    any(c[0] == "put" and c[1] == "picture_local_dimming" for c in adb_sdr.calls)
                )

        # 2b) 仅 HDR 预设但 hdr_values 不含 picture_mode 时，SDR 组合只返回共享项
        hdr_no_mode = {
            "values": {"volume_music_speaker": 30},
            "hdr_values": {"picture_backlight": 90},
        }
        self.assertEqual(
            presets.compose_preset_values(hdr_no_mode, is_hdr=False),
            {"volume_music_speaker": 30},
        )

        # 2c) 旧版单槽 HDR 预设（HDR 参数直接存在 values 中、无 hdr_values）：
        #     HDR 下保留全部 HDR 参数；SDR 下仅路由 picture_mode + 共享项，绝不把 HDR 背光/控光灌进 SDR
        for legacy_hdr_mode, expected_sdr_mode in ((18, 14), (16, 10), (17, 9)):
            with self.subTest(legacy_hdr=legacy_hdr_mode, expected_sdr=expected_sdr_mode):
                legacy_vals = full_values(mode=legacy_hdr_mode, volume_music_speaker=52)
                legacy_vals["picture_backlight"] = 100
                legacy_vals["xiaomi_picture_backlight"] = 100
                legacy_vals["picture_local_dimming"] = 3
                legacy_preset = {"values": legacy_vals}

                composed_legacy_hdr = presets.compose_preset_values(legacy_preset, is_hdr=True)
                self.assertEqual(composed_legacy_hdr, legacy_vals)

                composed_legacy_sdr = presets.compose_preset_values(legacy_preset, is_hdr=False)
                self.assertEqual(composed_legacy_sdr["picture_mode"], expected_sdr_mode)
                self.assertEqual(composed_legacy_sdr["volume_music_speaker"], 52)
                self.assertNotIn("picture_backlight", composed_legacy_sdr)
                self.assertNotIn("picture_local_dimming", composed_legacy_sdr)
                self.assertNotIn("picture_contrast", composed_legacy_sdr)

                adb_legacy_sdr = FakeAdb()
                res_legacy_sdr = presets.apply_preset(adb_legacy_sdr, composed_legacy_sdr, is_hdr=False)
                self.assertEqual(res_legacy_sdr.failed, [])
                self.assertIn("画面模式", res_legacy_sdr.applied)
                self.assertIn("音量", res_legacy_sdr.applied)
                self.assertIn("背光", [name for name, _ in res_legacy_sdr.skipped])
                self.assertIn(("put", "picture_mode", str(expected_sdr_mode), True), adb_legacy_sdr.calls)
                self.assertFalse(
                    any(c[0] == "jni_set" and c[1] == "g_disp__disp_back_light" for c in adb_legacy_sdr.calls)
                )
                self.assertFalse(
                    any(c[0] == "put" and c[1] == "picture_local_dimming" for c in adb_legacy_sdr.calls)
                )

        # 3) 双槽预设：SDR 与 HDR 画质严格隔离，共享项两边共用，options 同步生效
        dual = {
            "values": {
                "picture_mode": 14,
                "picture_backlight": 42,
                "picture_contrast": 55,
                "volume_music_speaker": 60,
                "freesync": 1,
            },
            "hdr_values": {
                "picture_mode": 18,
                "picture_backlight": 98,
                "picture_local_dimming": 3,
            },
        }
        dual_sdr = presets.compose_preset_values(dual, is_hdr=False)
        self.assertEqual(dual_sdr["picture_mode"], 14)
        self.assertEqual(dual_sdr["picture_backlight"], 42)
        self.assertEqual(dual_sdr["picture_contrast"], 55)
        self.assertNotIn("picture_local_dimming", dual_sdr)
        self.assertEqual(dual_sdr["volume_music_speaker"], 60)
        self.assertEqual(dual_sdr["freesync"], 1)

        dual_hdr = presets.compose_preset_values(dual, is_hdr=True)
        self.assertEqual(dual_hdr["picture_mode"], 18)
        self.assertEqual(dual_hdr["picture_backlight"], 98)
        self.assertEqual(dual_hdr["picture_local_dimming"], 3)
        self.assertNotIn("picture_contrast", dual_hdr)
        self.assertEqual(dual_hdr["volume_music_speaker"], 60)
        self.assertEqual(dual_hdr["freesync"], 1)

        no_pic_opts = {"picture": False, "audio": True, "display_sync": False, "game_tools": False, "screen_light": False}
        self.assertEqual(
            presets.compose_preset_values(dual, is_hdr=True, options=no_pic_opts),
            {"volume_music_speaker": 60},
        )
        self.assertEqual(
            presets.compose_preset_values(dual, is_hdr=False, options=no_pic_opts),
            {"volume_music_speaker": 60},
        )


if __name__ == "__main__":
    unittest.main()
