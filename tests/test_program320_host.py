"""程序联动的宿主边界：预设投影、时间任务链与人工交接。"""

import copy
import unittest
from contextlib import contextmanager
from types import MethodType, SimpleNamespace
from unittest import mock

import _isolation  # noqa: F401


_qt_application = None


def setUpModule():
    global _qt_application
    from PyQt6.QtWidgets import QApplication

    _qt_application = QApplication.instance() or QApplication([])


class FakeTimer:
    def __init__(self, *_args):
        self.active = False
        self.starts = 0
        self.timeout = SimpleNamespace(connect=lambda _fn: None)

    def start(self, *_args):
        self.active = True
        self.starts += 1

    def stop(self):
        self.active = False

    def isActive(self):
        return self.active

    def setSingleShot(self, _value):
        pass

    def setInterval(self, _value):
        pass


class FakeAdb:
    def __init__(self):
        self.depth = 0
        self.writes = []
        self.fail = False

    @contextmanager
    def transaction(self):
        self.depth += 1
        try:
            yield
        finally:
            self.depth -= 1

    def get(self, _key, check=False):
        return "29"

    def jni_set(self, key, value, check=False):
        self.writes.append((key, value))
        if self.fail:
            raise RuntimeError("device write failed")

    def refresh_pq(self, check=False):
        if self.fail:
            raise RuntimeError("device refresh failed")


class FakeController:
    def __init__(self, host, enabled=True):
        self.host = host
        self.config = {"enabled": enabled, "selected_id": "game"}
        self.begins = []
        self.ends = []
        self.raise_begin = False
        self.toggle_pause = mock.Mock()
        self.run_pre_switch_launch = mock.Mock()

    def begin_manual(self, on):
        if self.raise_begin:
            raise RuntimeError("ledger unavailable")
        self.host._mode_320_intent_seq = getattr(self.host, "_mode_320_intent_seq", 0) + 1
        self.host._manual_320_pending = True
        token = self.host._mode_320_intent_seq
        self.begins.append((on, token))
        return token

    def end_manual(self, token):
        self.ends.append(token)
        if token == self.host._mode_320_intent_seq:
            self.host._manual_320_pending = False


class Program320HostTests(unittest.TestCase):
    def setUp(self):
        from mimonitor_toolbox import display_features

        self.module = display_features
        self.settings = {"presets": [], "active_preset_id": None, "auto_tasks": []}
        self.saved = []
        self.addCleanup(mock.patch.stopall)
        mock.patch.object(display_features, "load_settings", side_effect=lambda: copy.deepcopy(self.settings)).start()
        mock.patch.object(display_features, "update_settings", side_effect=self._save).start()
        mock.patch.object(display_features, "QTimer", FakeTimer).start()
        mock.patch.object(display_features, "emit_detail_log").start()

        class Host(display_features.DisplayFeaturesMixin):
            def __init__(self):
                self.adb = FakeAdb()
                self.adb_connected = True
                self.current_vals = {}
                self.sample = {"mode_320": 1, "picture_backlight": 80}
                self._hdr_windows_state = False
                self._preset_sync_dirty = False
                self._preset_sync_timer = FakeTimer()
                self._cycle_hotkey_pending = {}
                self._cycle_hotkey_timers = {}
                self._control_rollback_values = {}
                self._page_loaded = set()
                self._auto_task_checking = False
                self._auto_task_active_id = None
                self._auto_task_waiting_id = None
                self._auto_task_deferred_id = None
                self.values_signal = mock.Mock()
                self.jni_values_signal = mock.Mock()
                self.logs = []
                self.actions = []
                self.applications = []
                self.defer_actions = False
                self.defer_apply = False
                self.dispatch_error = False
                self.apply_result = object()
                self._refresh_preset_views = mock.Mock()
                self._goto_picture_page = mock.Mock()
                self._refresh_pages = mock.Mock()
                self._optimistic_highlight = mock.Mock()
                self._mark_adb_busy = mock.Mock()
                self._suppress_display_change_refresh = mock.Mock()
                self.effective_hotkey_delay = lambda: 0.8

            def log(self, text):
                self.logs.append(text)

            def check_connection(self):
                return self.adb_connected

            def _read_picture_values(self):
                if self.adb.depth == 0:
                    raise AssertionError("sample must be captured inside a transaction")
                return dict(self.sample)

            def _run_adb_action(self, label, operation, on_success=None, on_failure=None):
                if self.dispatch_error:
                    raise RuntimeError("dispatch failed")
                self.actions.append((operation, on_success, on_failure))
                if not self.defer_actions:
                    try:
                        operation()
                    except Exception:
                        if on_failure:
                            on_failure()
                        else:
                            raise
                    else:
                        if on_success:
                            on_success()

            def _apply_picture_values(self, values, label, before_apply=None,
                                      on_finished=None, **_kwargs):
                self._preset_sync_timer.stop()
                self._preset_sync_dirty = False
                self.applications.append((dict(values), on_finished, before_apply))
                if before_apply:
                    with self.adb.transaction():
                        before_apply(self._read_picture_values())
                if not self.defer_apply and on_finished:
                    on_finished(self.apply_result)

        self.host = Host()

    def test_queued_preset_loses_to_newer_manual_choice(self):
        host = self.host
        host._program320_controller = FakeController(host)
        host._apply_picture_values = MethodType(self.module.DisplayFeaturesMixin._apply_picture_values, host)
        host.defer_actions = True
        host._current_hdr_signal_state = lambda: False
        host._preset_suppress_seconds = lambda: 10
        with mock.patch.object(self.module, 'apply_preset') as apply:
            host._invoke_manual_preset_values({'mode_320': 1}, 'preset')
            host._begin_manual_320(False)
            operation, success, _ = host.actions.pop()
            operation()
            success()
            apply.assert_not_called()
            self.assertEqual(host.current_vals, {})
            self.assertTrue(host._manual_320_pending)

    def test_baseline_before_queued_completion(self):
        host = self.host
        host._program320_controller = FakeController(host)
        host._program320_controller.journal = SimpleNamespace(record={'before_raw': 2})
        self.assertEqual(host._program320_baseline(), 0)
        host._program320_controller.journal.record = None
        self.assertIsNone(host._program320_baseline())

    def test_empty_sample_retries_if_dirty(self):
        self.settings['active_preset_id'] = 'abc'
        self.host.active_preset_id = lambda: 'abc'
        self.host._preset_sync_dirty = True
        self.host.sample = {}
        self.host._sync_active_preset()
        self.assertTrue(self.host._preset_sync_timer.active)
        self.assertTrue(self.host._preset_sync_dirty)

    def test_reconnect_restarts_lost_debounce(self):
        host = self.host
        host._program320_controller = FakeController(host)
        host._preset_sync_dirty = True
        host.adb_connected = False
        host.active_preset_id = lambda: 'abc'
        host._sync_active_preset()
        host.adb_connected = True
        host._auto_task_tick()
        self.assertTrue(host._preset_sync_timer.active)

    def _save(self, changes):
        self.saved.append(copy.deepcopy(changes))
        self.settings.update(copy.deepcopy(changes))
        return copy.deepcopy(self.settings)

    def _protect(self, before=0):
        self.host._pl_lease_gen = 7
        self.host._pl_before_mode = before

    def _controller(self, enabled=True):
        controller = FakeController(self.host, enabled)
        self.host._program320_controller = controller
        return controller

    def _preset(self, values=None):
        self.settings["presets"] = [{
            "id": "p", "name": "P", "values": dict(values or {"picture_backlight": 20}),
        }]
        self.settings["active_preset_id"] = "p"

    def _schedule_sync(self):
        self.host._preset_sync_dirty = True
        self.host.defer_actions = True
        self.host._sync_active_preset()
        return self.host.actions[-1]

    def _tasks(self):
        self.settings["presets"] = [
            {"id": "p", "name": "P", "values": {"mode_320": 1, "picture_backlight": 20}},
        ]
        self.settings["auto_tasks"] = [
            {"id": "a", "preset_id": "p", "start": "08:00", "end": "09:00"},
            {"id": "b", "preset_id": "p", "start": "09:00", "end": "10:00"},
        ]
        return self.settings["auto_tasks"]

    def test_picture_change_counts_edits_even_without_active_preset(self):
        self.host._note_picture_change()
        self.assertEqual(self.host._pl_edit_seq, 1)
        self.assertFalse(self.host._preset_sync_dirty)
        self._preset()
        self.host._note_picture_change()
        self.assertEqual(self.host._pl_edit_seq, 2)
        self.assertTrue(self.host._preset_sync_dirty)

    def test_sync_preserves_existing_preset_value_and_key_presence(self):
        for old in ({}, {"mode_320": 0}, {"mode_320": 1}):
            with self.subTest(old=old):
                self._preset({"picture_backlight": 20, **old})
                self._protect(before=0)
                self.host.sample = {"picture_backlight": 80, "mode_320": 0}
                self.host._preset_sync_dirty = True
                self.host._sync_active_preset()
                self.assertEqual(self.settings["presets"][0]["values"], {"picture_backlight": 80, **old})
                self.assertFalse(self.host._preset_sync_dirty)
                self.assertEqual(self.host.sample["mode_320"], 0)

    def test_unprotected_sync_saves_manual_mode_normally(self):
        self._preset()
        self.host._sync_active_preset()
        self.assertEqual(self.settings["presets"][0]["values"]["mode_320"], 1)

    def test_sync_uses_latest_preset_old_mode_at_callback_not_queue_time(self):
        self._preset({"picture_backlight": 20, "mode_320": 1})
        self._protect()
        operation, success, _failure = self._schedule_sync()
        operation()
        self.settings["presets"][0]["values"]["mode_320"] = 0
        success()
        self.assertEqual(self.settings["presets"][0]["values"]["mode_320"], 0)
        self.assertEqual(self.settings["presets"][0]["values"]["picture_backlight"], 80)

    def test_stale_sync_rejects_each_generation_edit_and_target_mismatch(self):
        for cause in ("queued_generation", "callback_generation", "edit", "target"):
            with self.subTest(cause=cause):
                self._preset()
                self._protect()
                operation, success, _failure = self._schedule_sync()
                if cause == "queued_generation":
                    self.host._pl_lease_gen += 1
                operation()
                if cause == "callback_generation":
                    self.host._pl_lease_gen += 1
                elif cause == "edit":
                    self.host._pl_edit_seq = getattr(self.host, "_pl_edit_seq", 0) + 1
                elif cause == "target":
                    self.settings["active_preset_id"] = "other"
                self.saved.clear()
                starts = self.host._preset_sync_timer.starts
                success()
                self.assertEqual(self.saved, [])
                self.assertTrue(self.host._preset_sync_dirty)
                self.assertFalse(self.host._preset_sync_inflight)
                self.assertEqual(self.host._preset_sync_timer.starts, starts + 1)

    def test_stale_callback_does_not_resurrect_already_flushed_dirty(self):
        self._preset()
        operation, success, _failure = self._schedule_sync()
        operation()
        self.host._preset_sync_dirty = False
        self.host._pl_lease_gen = 1
        starts = self.host._preset_sync_timer.starts
        success()
        self.assertFalse(self.host._preset_sync_dirty)
        self.assertEqual(self.host._preset_sync_timer.starts, starts)
        self.assertEqual(self.saved, [])

    def test_dirty_edit_is_saved_by_clean_resample_after_stale_callback(self):
        self._preset({"picture_backlight": 20, "mode_320": 0})
        self._protect()
        operation, success, _failure = self._schedule_sync()
        operation()
        self.host._pl_lease_gen += 1
        success()
        self.host._preset_sync_timer.stop()
        self.host.sample["picture_backlight"] = 91
        operation, success, _failure = self._schedule_sync()
        operation()
        success()
        self.assertEqual(self.settings["presets"][0]["values"], {"picture_backlight": 91, "mode_320": 0})
        self.assertFalse(self.host._preset_sync_dirty)

    def test_sync_failure_releases_inflight_and_keeps_dirty_for_retry(self):
        self._preset()
        _operation, _success, failure = self._schedule_sync()
        self.assertTrue(self.host._preset_sync_inflight)
        failure()
        self.assertFalse(self.host._preset_sync_inflight)
        self.assertTrue(self.host._preset_sync_dirty)
        self.assertTrue(self.host._preset_sync_timer.isActive())

    def test_new_preset_and_undo_slot_project_before_device_value(self):
        for before in (0, 1):
            with self.subTest(before=before):
                self.settings.update(presets=[], active_preset_id=None)
                self._protect(before)
                self.host.sample = {"mode_320": 1 - before, "picture_backlight": 80}
                self.host.create_preset_from_current("New")
                self.assertEqual(self.settings["presets"][0]["values"]["mode_320"], before)
                self.assertEqual(self.settings["preset_snapshot"]["values"]["mode_320"], before)

    def test_hdr_create_keeps_projected_mode_in_shared_values_not_hdr_slot(self):
        self._protect(before=0)
        self.host._hdr_windows_state = True
        self.host.sample = {"mode_320": 1, "picture_mode": 18, "picture_backlight": 80}
        self.host.create_preset_from_current("HDR")
        created = self.settings["presets"][0]
        self.assertEqual(created["values"], {"mode_320": 0})
        self.assertEqual(created["hdr_values"]["picture_backlight"], 80)
        self.assertEqual(self.settings["preset_snapshot"]["values"]["mode_320"], 0)

    def test_create_rejects_generation_change_after_sampling(self):
        self._protect()
        self.host.defer_actions = True
        self.host.create_preset_from_current("New")
        operation, success, _failure = self.host.actions[-1]
        operation()
        self.host._pl_lease_gen += 1
        success()
        self.assertEqual(self.saved, [])
        self.assertEqual(self.host.logs[-1], "显示模式切换中，请稍后再保存预设")

    def test_create_empty_sample_is_not_turned_into_mode_only_preset(self):
        self._protect()
        self.host.sample = {}
        self.host.create_preset_from_current("New")
        self.assertEqual(self.saved, [])
        self.assertEqual(self.host.logs[-1], "没能读到当前设置，预设未创建")

    def test_applying_from_baseline_projects_undo_slot_not_target(self):
        self._preset({"picture_backlight": 20})
        self.settings["active_preset_id"] = None
        self._protect(before=0)
        self.host.apply_preset_by_id("p")
        self.assertEqual(self.settings["preset_snapshot"]["values"]["mode_320"], 0)
        self.assertNotIn("mode_320", self.host.applications[-1][0])
        self.assertEqual(self.host.sample["mode_320"], 1)

    def test_switch_remember_and_restore_flush_preserve_each_preset_mode(self):
        for action in ("switch", "restore"):
            for old in ({}, {"mode_320": 0}, {"mode_320": 1}):
                with self.subTest(action=action, old=old):
                    self._preset({"picture_backlight": 20, **old})
                    self.settings["presets"].append({"id": "q", "name": "Q", "values": {"picture_backlight": 30}})
                    self.settings["preset_snapshot"] = {"values": {"picture_backlight": 10}}
                    self._protect(before=0)
                    self.host._preset_sync_dirty = True
                    if action == "switch":
                        self.host.apply_preset_by_id("q")
                    else:
                        self.host.restore_preset_snapshot()
                    self.assertEqual(self.settings["presets"][0]["values"], {"picture_backlight": 80, **old})

    def test_manual_mode_success_and_failure_always_end_exact_token(self):
        controller = self._controller()
        self.host._320(True)
        self.host.adb.fail = True
        self.host._320(False)
        self.assertEqual(controller.begins, [(True, 1), (False, 2)])
        self.assertEqual(controller.ends, [1, 2])
        self.assertEqual(self.host.adb.writes[0][1], 3)
        self.assertEqual(self.host.adb.writes[1][1], 2)

    def test_manual_begin_error_prevents_mode_and_preset_writes(self):
        controller = self._controller()
        controller.raise_begin = True
        self.host._320(True)
        self._preset({"mode_320": 1})
        self.host.apply_preset_by_id("p")
        self.assertEqual(self.host.adb.writes, [])
        self.assertEqual(self.host.actions, [])
        self.assertEqual(self.host.applications, [])
        self.assertEqual(controller.ends, [])

    def test_manual_mode_disconnect_and_dispatch_error_end_tokens(self):
        controller = self._controller()
        self.host.adb_connected = False
        self.host._320(False)
        self.host.adb_connected = True
        self.host.dispatch_error = True
        with self.assertRaisesRegex(RuntimeError, "dispatch failed"):
            self.host._320(True)
        self.assertEqual(controller.ends, [1, 2])
        self.assertEqual(self.host.adb.writes, [])

    def test_preset_handoff_depends_on_composed_mode_key(self):
        controller = self._controller()
        self._preset({"mode_320": 1, "picture_backlight": 20})
        self.settings["presets"][0]["options"] = {"display_sync": False}
        self.host.apply_preset_by_id("p")
        self.assertEqual(controller.begins, [])
        self.settings["presets"][0]["options"] = {"display_sync": True}
        self.host.apply_preset_by_id("p")
        self.assertEqual(controller.begins, [(True, 1)])
        self.assertEqual(controller.ends, [1])

    def test_restore_handoff_only_when_snapshot_composes_mode(self):
        controller = self._controller()
        self._preset()
        self.settings["preset_snapshot"] = {"values": {"picture_backlight": 10}}
        self.host.restore_preset_snapshot()
        self.assertEqual(controller.begins, [])
        self.settings["preset_snapshot"] = {"values": {"mode_320": "0"}}
        self.host.restore_preset_snapshot()
        self.assertEqual(controller.begins, [(False, 1)])
        self.assertEqual(controller.ends, [1])

    def test_preset_failure_callback_without_error_argument_ends_handoff(self):
        controller = self._controller()
        self._preset({"mode_320": 1})
        self.host._apply_picture_values = MethodType(self.module.DisplayFeaturesMixin._apply_picture_values, self.host)
        with mock.patch.object(self.module, "apply_preset", side_effect=RuntimeError("write failed")):
            self.host.apply_preset_by_id("p")
        self.assertEqual(controller.ends, [1])
        self.assertTrue(any("失败" in line for line in self.host.logs))

    def test_preset_callback_error_still_ends_handoff_once(self):
        controller = self._controller()
        self._preset({"mode_320": 1})
        self.host._refresh_preset_views.side_effect = RuntimeError("view failed")
        with self.assertRaisesRegex(RuntimeError, "view failed"):
            self.host.apply_preset_by_id("p")
        self.assertEqual(controller.ends, [1])

    def test_hotkey_mode_registers_before_countdown_and_reuses_token(self):
        controller = self._controller()
        self.host.current_vals["mode_320"] = 0
        self.host.trigger_hotkey_action("mode_320_toggle")
        self.assertEqual(controller.begins, [(True, 1)])
        self.assertTrue(self.host._manual_320_pending)
        self.assertEqual(self.host.adb.writes, [])
        self.host._commit_cycle_hotkey_action("mode_320_toggle")
        self.assertEqual(controller.begins, [(True, 1)])
        self.assertEqual(controller.ends, [1])
        self.assertEqual(self.host.adb.writes[0][1], 3)

    def test_repeated_mode_hotkey_releases_old_and_commits_latest_token(self):
        controller = self._controller()
        self.host.current_vals["mode_320"] = 0
        self.host.trigger_hotkey_action("mode_320_toggle")
        self.host.trigger_hotkey_action("mode_320_toggle")
        self.assertEqual(controller.begins, [(True, 1), (False, 2)])
        self.assertEqual(controller.ends, [1])
        self.assertTrue(self.host._manual_320_pending)
        self.host._commit_cycle_hotkey_action("mode_320_toggle")
        self.assertEqual(controller.ends, [1, 2])
        self.assertEqual(self.host.adb.writes[0][1], 2)

    def test_old_countdown_does_not_write_or_overwrite_new_manual_ui(self):
        controller = self._controller()
        self.host.current_vals["mode_320"] = 0
        self.host.trigger_hotkey_action("mode_320_toggle")
        self.host._320(False)
        self.host.adb.writes.clear()
        self.host._optimistic_highlight.reset_mock()
        self.host.osd = mock.Mock()
        self.host._commit_cycle_hotkey_action("mode_320_toggle")
        self.assertEqual(self.host.adb.writes, [])
        self.assertEqual(self.host.current_vals["mode_320"], 0)
        self.host._optimistic_highlight.assert_not_called()
        self.host.osd.end_countdown.assert_not_called()
        self.assertEqual(controller.ends, [2, 1])

    def test_old_manual_worker_is_cancelled_inside_transaction(self):
        controller = self._controller()
        self.host.defer_actions = True
        self.host._320(True)
        old_operation, old_success, _old_failure = self.host.actions[-1]
        self.host._320(False)
        operation, success, _failure = self.host.actions[-1]
        operation()
        success()
        old_operation()
        old_success()
        self.assertEqual(self.host.adb.writes, [("g_fusion_picture__dp_edid_version", 2)])
        self.assertEqual(self.host.current_vals["mode_320"], 0)
        self.assertEqual(self.host._optimistic_highlight.call_args_list, [mock.call("mode_320", 0)])
        self.assertEqual(controller.ends, [2, 1])

    def test_old_manual_success_or_failure_callback_cannot_restore_old_ui(self):
        for old_ok in (True, False):
            with self.subTest(old_ok=old_ok):
                controller = self._controller()
                self.host.defer_actions = True
                self.host._320(True)
                old_operation, old_success, old_failure = self.host.actions[-1]
                old_operation()
                self.host._320(False)
                operation, success, _failure = self.host.actions[-1]
                operation()
                success()
                self.host._optimistic_highlight.reset_mock()
                (old_success if old_ok else old_failure)()
                self.assertEqual(self.host.current_vals["mode_320"], 0)
                self.host._optimistic_highlight.assert_not_called()
                self.assertEqual(controller.ends, [controller.begins[1][1], controller.begins[0][1]])

    def test_cancel_stale_countdown_does_not_roll_back_latest_ui(self):
        controller = self._controller()
        self.host.current_vals["mode_320"] = 0
        self.host.trigger_hotkey_action("mode_320_toggle")
        self.host._320(True)
        self.host._optimistic_highlight.reset_mock()
        self.host._cancel_cycle_hotkey_action("mode_320_toggle")
        self.assertEqual(self.host.current_vals["mode_320"], 1)
        self.host._optimistic_highlight.assert_not_called()
        self.assertEqual(controller.ends, [2, 1])

    def test_mode_countdown_cancel_or_disconnect_releases_token(self):
        controller = self._controller()
        self.host.current_vals["mode_320"] = 0
        self.host.trigger_hotkey_action("mode_320_toggle")
        self.host._cancel_cycle_hotkey_action("mode_320_toggle")
        self.assertEqual(self.host.current_vals["mode_320"], 0)
        self.assertFalse(self.host._cycle_hotkey_timers["mode_320_toggle"].isActive())
        self.host.trigger_hotkey_action("mode_320_toggle")
        self.host.adb_connected = False
        self.host._commit_cycle_hotkey_action("mode_320_toggle")
        self.assertEqual(controller.ends, [1, 2])
        self.assertEqual(self.host.adb.writes, [])

    def test_countdown_begin_failure_cancels_previous_pending_write(self):
        controller = self._controller()
        self.host.current_vals["mode_320"] = 0
        self.host.trigger_hotkey_action("mode_320_toggle")
        controller.raise_begin = True
        self.host.trigger_hotkey_action("mode_320_toggle")
        self.host._commit_cycle_hotkey_action("mode_320_toggle")
        self.assertEqual(controller.ends, [1])
        self.assertEqual(self.host.adb.writes, [])

    def test_immediate_mode_hotkey_still_uses_only_one_manual_token(self):
        controller = self._controller()
        self.host.effective_hotkey_delay = lambda: 0
        self.host.current_vals["mode_320"] = 0
        self.host.trigger_hotkey_action("mode_320_toggle")
        self.assertEqual(controller.begins, [(True, 1)])
        self.assertEqual(controller.ends, [1])

    def test_pause_works_but_retired_launch_hotkey_is_ignored(self):
        controller = self._controller()
        self.host.adb_connected = False
        self.host.trigger_hotkey_action("program320_pause_toggle")
        self.host.trigger_hotkey_action("program320_play_selected")
        controller.toggle_pause.assert_called_once_with()
        controller.run_pre_switch_launch.assert_not_called()

    def test_missing_controller_remains_compatible_and_counts_one_intent(self):
        self.host.effective_hotkey_delay = lambda: 0
        self.host.current_vals["mode_320"] = 0
        self.host.trigger_hotkey_action("program320_pause_toggle")
        self.host.trigger_hotkey_action("program320_play_selected")
        self.host.trigger_hotkey_action("mode_320_toggle")
        self.assertEqual(self.host._mode_320_intent_seq, 1)

    def test_mode_transition_busy_guard_defaults_false_for_old_hosts(self):
        bare = SimpleNamespace()
        self.assertFalse(self.module.DisplayFeaturesMixin._adb_channel_busy(bare))
        bare._pl_mode_transition_active = True
        self.assertTrue(self.module.DisplayFeaturesMixin._adb_channel_busy(bare))

    def test_time_task_defers_pending_edits_timer_and_inflight_samples(self):
        controller = self._controller()
        task = self._tasks()[0]
        with mock.patch.object(self.module, "find_active_task", return_value=task), \
                mock.patch.object(self.host, "_start_auto_task") as start:
            self.host._preset_sync_dirty = True
            self.host._auto_task_tick()
            self.host._preset_sync_dirty = False
            self.host._preset_sync_timer.start()
            self.host._auto_task_tick()
            self.host._preset_sync_timer.stop()
            self.host._preset_sync_inflight = True
            self.host._auto_task_tick()
            start.assert_not_called()
            controller.config["enabled"] = False
            self.host._auto_task_tick()
            start.assert_called_once()

    def test_new_enabled_task_chain_strips_application_snapshot_and_restore(self):
        self._controller()
        tasks = self._tasks()
        original = copy.deepcopy(tasks)
        self.host._start_auto_task(tasks[0])
        self.assertNotIn("mode_320", self.host.applications[-1][0])
        self.assertNotIn("mode_320", self.settings["auto_tasks"][0]["snapshot"]["values"])
        self.assertEqual(tasks, original)
        self.assertEqual(self.settings["presets"][0]["values"]["mode_320"], 1)
        self.host._end_auto_task("a")
        self.assertNotIn("mode_320", self.host.applications[-1][0])
        self.assertIsNone(self.host._auto_task_active_id)
        self.assertFalse(hasattr(self.host, "_pl_task_chain_strip_320"))

    def test_task_policy_uses_settings_when_controller_is_missing(self):
        self.settings["program_320"] = {"enabled": True}
        tasks = self._tasks()
        self.host._start_auto_task(tasks[0])
        self.assertNotIn("mode_320", self.host.applications[-1][0])

    def test_chain_dispatch_policy_is_captured_before_config_changes(self):
        controller = self._controller()
        tasks = self._tasks()
        self.host.defer_apply = True
        self.host._start_auto_task(tasks[0])
        controller.config["enabled"] = False
        self.host.applications[-1][1](object())
        self.assertNotIn("mode_320", self.settings["auto_tasks"][0]["snapshot"]["values"])
        self.host.defer_apply = False
        self.host._start_auto_task(tasks[1], previous_task_id="a")
        self.assertNotIn("mode_320", self.host.applications[-1][0])
        self.assertNotIn("mode_320", self.settings["auto_tasks"][1]["snapshot"]["values"])
        self.host._end_auto_task("b")
        self.assertNotIn("mode_320", self.host.applications[-1][0])
        self.host._start_auto_task(tasks[0])
        self.assertIn("mode_320", self.host.applications[-1][0])

    def test_old_chain_keeps_its_restore_baseline_when_link_enabled_midchain(self):
        controller = self._controller(enabled=False)
        tasks = self._tasks()
        self.host.sample["mode_320"] = 0
        self.host._start_auto_task(tasks[0])
        controller.config["enabled"] = True
        self.host._start_auto_task(tasks[1], previous_task_id="a")
        self.assertIn("mode_320", self.host.applications[-1][0])
        self.assertEqual(self.settings["auto_tasks"][1]["snapshot"]["values"]["mode_320"], 0)
        self.host._end_auto_task("b")
        self.assertEqual(self.host.applications[-1][0]["mode_320"], 0)
        self.host._start_auto_task(tasks[0])
        self.assertNotIn("mode_320", self.host.applications[-1][0])

    def test_carried_snapshot_is_stripped_without_mutating_original_dict(self):
        self._controller()
        tasks = self._tasks()
        baseline = {"values": {"mode_320": 1, "picture_backlight": 10}, "active_preset_id": None}
        tasks[0]["snapshot"] = baseline
        self.host._pl_task_chain_strip_320 = True
        self.host._start_auto_task(tasks[1], previous_task_id="a")
        self.assertEqual(baseline["values"]["mode_320"], 1)
        self.assertNotIn("mode_320", self.settings["auto_tasks"][1]["snapshot"]["values"])
        self.assertIsNone(self.host.applications[-1][2])

    def test_restore_uses_dispatch_policy_and_retains_chain_flag_on_failure(self):
        controller = self._controller()
        tasks = self._tasks()
        baseline = {"values": {"mode_320": 1, "picture_backlight": 10}}
        tasks[0]["snapshot"] = baseline
        self.host._auto_task_active_id = "a"
        self.host.defer_apply = True
        self.host._end_auto_task("a")
        self.assertNotIn("mode_320", self.host.applications[-1][0])
        self.assertEqual(baseline["values"]["mode_320"], 1)
        controller.config["enabled"] = False
        self.host._pl_task_chain_strip_320 = True
        self.host.applications[-1][1](None)
        self.assertEqual(self.host._auto_task_active_id, "a")
        self.assertTrue(self.host._pl_task_chain_strip_320)
        self.host.applications[-1][1](object())
        self.assertFalse(hasattr(self.host, "_pl_task_chain_strip_320"))


if __name__ == "__main__":
    unittest.main()
