import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from mimonitor_toolbox.program320_core import (
    DESKTOP, DP_KEY, GAME, Presence, matches, normalize_config, raw_mode, recovery,
)
from mimonitor_toolbox.program320_port import Cancelled, Journal, ModePort


class Rules(unittest.TestCase):
    def test_old_config_inherits_exit_delay_and_last_game_wins(self):
        c = normalize_config(dict(exit_ms=8000, rules=[dict(id='a', exe='a.exe'),
                             dict(id='b', exe='b.exe', exit_ms=500, exit_popup=False)]))
        self.assertEqual(normalize_config(c), c)
        self.assertEqual(c['rules'][0]['exit_ms'], 8000)
        self.assertTrue(c['rules'][0]['enter_popup'])
        p = Presence()
        p.sample({'a', 'b'}, 100)
        p.sample({'b'}, 101)
        p.sample(set(), 102)
        self.assertFalse(p.exit_rule(c)['exit_popup'])
        self.assertIsNone(p.desired(c, 102.49))
        self.assertIs(p.desired(c, 102.5), False)

    def test_defaults_and_invalid_rules(self):
        c = normalize_config({'enabled': 'true', 'rules': [None, {'id': '1', 'exe': 'x.bat'}]})
        self.assertFalse(c['enabled'])
        self.assertEqual((c['poll_ms'], c['exit_ms'], c['rules']), (300, 6000, []))

    def test_overlap_and_unknown(self):
        c = normalize_config({'rules': [dict(id='a', exe='a.exe'), dict(id='b', exe='b.exe', enter_ms=500)]})
        p = Presence()
        for now, ids, result in [(0, {'a'}, True), (1, {'a', 'b'}, True), (2, {'b'}, True),
                                  (3, set(), None), (8, None, None), (19, set(), None),
                                  (24, {'b'}, None), (25, {'b'}, True), (26, set(), None), (32, set(), False)]:
            p.sample(ids, now)
            self.assertIs(p.desired(c, now), result)

    def test_strict_read(self):
        for value in (True, 3., -1, None, '23', '03'):
            with self.assertRaises(ValueError):
                raw_mode(value)
        self.assertEqual(raw_mode(' 3 '), 3)
        self.assertTrue(matches((1920, 1080, 319), GAME))
        self.assertFalse(matches((1920, 1080, 160), GAME))


class Device(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name) / 'state.json'
        self.state = Journal(self.path)
        self.adb = Mock(serial='device')
        self.adb.transaction.return_value = threading.RLock()
        self.adb.shell.return_value = 'S\nM\n29\n1'
        self.raw = 2
        self.adb.jni_batch_get.side_effect = lambda keys, check: {DP_KEY: self.raw}
        self.config = normalize_config(dict(serialno='S', model='M'))
        self.port = ModePort(self.adb, self.state)
        self.guard = Mock()
        mock = patch('mimonitor_toolbox.program320_port.adb_run', side_effect=self.send)
        self.run = mock.start()
        self.addCleanup(mock.stop)

    def send(self, args, **kw):
        record = Journal(self.path).record
        self.assertIn(record['phase'], ('prepared', 'restoring'))
        self.assertEqual(args[:3], ['-s', 'device', 'shell'])
        self.assertIn(DP_KEY, args[3])
        self.assertNotIn('freesync', args[3])
        self.assertIn('power_picture_off', args[3])
        self.raw = 3 if record['phase'] == 'prepared' else 2
        return 'PROGRAM320_SENT'

    def switch(self, playing=True, **kwargs):
        return self.port.switch(self.config, playing, DESKTOP, self.guard, **kwargs)

    def test_round_trip(self):
        for _ in range(10):
            self.assertEqual(self.switch()[0], 'active')
            self.assertEqual(self.state.record['phase'], 'owned')
            self.assertEqual(self.switch(False), ('idle', DESKTOP))
            self.assertIsNone(Journal(self.path).record)
        self.assertEqual(self.run.call_count, 20)

    def test_initial_320(self):
        self.raw = 3
        self.switch()
        self.assertIsNone(self.state.record)
        self.config['force_restore'] = True
        self.switch()
        self.run.assert_not_called()
        self.assertEqual(self.state.record['before_raw'], 3)
        self.switch(False)
        self.assertEqual(self.raw, 2)

    @patch('mimonitor_toolbox.program320_port.time.sleep')
    def test_handshake_retries_only_reads_in_both_directions(self, sleep):
        self.adb.jni_batch_get.side_effect = [{DP_KEY: 2}, {}, {DP_KEY: -1}, {DP_KEY: 3},
                                              {DP_KEY: 3}, RuntimeError(), {DP_KEY: 2}]
        self.assertEqual(self.switch()[0], 'active')
        self.assertEqual(self.state.record['phase'], 'owned')
        self.assertEqual(self.switch(False), ('idle', DESKTOP))
        self.assertEqual(self.run.call_count, 2)
        self.assertEqual(sleep.call_count, 3)
        self.assertIsNone(self.state.record)

    def test_unwritable_record_fails_before_dispatch(self):
        with patch.object(Path, 'open', side_effect=PermissionError) as create:
            with self.assertRaises(PermissionError):
                self.switch()
            create.assert_called_once()
        self.run.assert_not_called()

    @patch('mimonitor_toolbox.program320_port.time.sleep')
    def test_unconfirmed_write_preserves_receipt(self, sleep):
        self.adb.jni_batch_get.side_effect = [{DP_KEY: 2}, {}, {}, {}]
        with patch('mimonitor_toolbox.program320_port.time.monotonic', side_effect=[0, 1, 6, 12]), self.assertRaises(ValueError):
            self.switch()
        self.assertEqual(Journal(self.path).record['phase'], 'sent')
        self.run.assert_called_once()

    def test_late_read_at_deadline_never_reissues_write(self):
        self.adb.jni_batch_get.side_effect = [{DP_KEY: 2}, {}, {}, {}, {DP_KEY: 3}]
        with patch('mimonitor_toolbox.program320_port.time.monotonic', side_effect=[0, 4, 8, 11.875]), \
                patch('mimonitor_toolbox.program320_port.time.sleep') as sleep:
            self.assertEqual(self.switch()[0], 'active')
            sleep.assert_called_with(0.125)
        self.assertEqual(self.state.record['phase'], 'owned')
        self.run.assert_called_once()

    def test_wrong_monitor_or_power(self):
        for value in ('S\nM\n30\n1', 'S\nM\n29\n0', 'x\nM\n29\n1', 'S\nx\n29\n1', ''):
            self.adb.shell.return_value = value
            with self.assertRaises(ValueError):
                self.switch()
        self.run.assert_not_called()

    def test_cancel_under_lock(self):
        self.guard.side_effect = [None, None, None, Cancelled()]
        with self.assertRaises(Cancelled):
            self.switch()
        self.run.assert_not_called()

    def test_manual_wins_in_flight(self):
        def manual(*args, **kw):
            record = self.state.record
            self.state.replace(record, dict(record, phase='manual_pending', manual_target_raw=3))
            self.raw = 3
            return 'PROGRAM320_SENT'
        self.run.side_effect = manual
        with self.assertRaises(Cancelled):
            self.switch()
        self.assertEqual(self.switch(False)[0], 'hold')
        self.assertIsNone(self.state.record)
        self.run.assert_called_once()

    def test_crash_decisions(self):
        self.switch()
        for phase, attempts, expected in [('prepared', 0, 'ask'), ('sent', 0, 'restore'), ('owned', 0, 'restore'),
                                         ('restoring', 1, 'restore'), ('restoring', 2, 'ask')]:
            record = dict(self.state.record, phase=phase, restore_attempts=attempts)
            self.assertEqual(recovery(record, 3, False), expected)
            self.assertEqual(recovery(record, 2, False), 'clear')
        self.assertEqual(recovery(self.state.record, 3, True), 'observe')

    def test_restart_budget(self):
        self.switch()
        self.run.side_effect = OSError()
        for attempt in (1, 2):
            with self.assertRaises(OSError):
                self.switch(False)
            self.port.journal = Journal(self.path)
            self.assertEqual(self.port.journal.record['restore_attempts'], attempt)
        self.assertEqual(self.switch(False)[0], 'ask')
        self.assertEqual(self.run.call_count, 3)

    def test_corrupt_preserved(self):
        self.path.write_text('{')
        bad = Journal(self.path)
        self.assertTrue(bad.corrupt)
        with self.assertRaises(Cancelled):
            bad.replace(None, None)
        self.assertEqual(self.path.read_text(), '{')


class Control(unittest.TestCase):
    def setUp(self):
        from PyQt6.QtCore import QObject
        from PyQt6.QtWidgets import QApplication
        from mimonitor_toolbox import program320_controller as controller
        self.app = QApplication.instance() or QApplication([])
        self.module = controller
        self.window = w = QObject()
        w.adb_connected = True
        w.adb = Mock(ip='display', endpoint_generation=0)
        w._cancel_pending_hdr_mode_follow = Mock()
        w._cancel_pending_hdr_preset_slot = Mock()
        w._refresh_pages = Mock()
        w.tray_icon = Mock()
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        state = Journal(Path(tmp.name) / 'record.json')
        with patch.object(controller, 'load_settings', return_value={}):
            self.ctrl = controller.Program320Controller(w, state)
        self.addCleanup(self.ctrl.shutdown)
        self.ctrl.config = normalize_config(dict(enabled=True, serialno='S', model='M', rules=[
            dict(id='a', exe='a.exe', launch_target='steam://rungameid/7')]))

    def test_hud_only_after_two_matching_samples_without_countdown(self):
        hud = self.ctrl._hud = Mock()
        self.window.osd = Mock()
        self.window.osd.isVisible.return_value = False
        for mode, title in [(self.module.GAME, '程序联动'), ((3840, 2160, 160), '已恢复')]:
            hud.reset_mock()
            self.ctrl._verify(mode)
            now = self.ctrl.verifying[1]
            with patch.object(self.module.win_processes, 'current_mode', return_value=mode):
                self.ctrl._check_display(now)
                hud.show_result.assert_not_called()
                self.ctrl._check_display(now + .3)
                hud.show_result.assert_not_called()
                self.assertEqual(self.ctrl._result_timer.interval(), 2000)
                self.assertTrue(self.ctrl._result_timer.isActive())
                self.ctrl._result_timer.stop()
                self.ctrl._show_result()
                hud.show_result.assert_called_once_with(title, '1080P 320Hz' if mode == GAME else '4K 160Hz')

    def test_hud_timeout_and_manual_priority(self):
        hud = self.window.osd = Mock()
        self.ctrl._hud = Mock()
        with patch.object(self.module.win_processes, 'current_mode', return_value=None):
            for visible in (True, False):
                hud.isVisible.return_value = visible
                self.ctrl._verify(self.module.GAME)
                self.ctrl._check_display(self.ctrl.verifying[1] + 31)
                if visible:
                    self.ctrl._hud.show_result.assert_not_called()
        self.ctrl._hud.show_result.assert_called_once_with('程序联动', '未确认')

    def _countdown_controller(self):
        c = self.ctrl
        c.endpoint = c._endpoint()
        self.window.osd = Mock()
        c._hud = Mock()
        c._hud.is_paused.return_value = False
        c._hud.remaining_seconds.return_value = 2
        c.config['rules'][0]['enter_ms'] = 3000
        c._dispatch = Mock()
        return c

    def test_cancel_prelaunch_runs_game_once_but_skips_automatic_enter(self):
        c = self._countdown_controller()
        with patch.object(self.module.win_processes, 'current_mode', return_value=DESKTOP), \
                patch.object(self.module.os, 'startfile', create=True) as start, \
                patch.object(self.module, 'monotonic', return_value=100) as clock:
            c.run_pre_switch_launch('a')
            c._hud.show_countdown.assert_called_once()
            c._hud.is_paused.return_value = True
            clock.return_value = 130
            c.tick()
            self.assertIn('暂停', c.last_status[0])
            c._cancel_switch()
            c._cancel_switch()
            start.assert_called_once_with('steam://rungameid/7')
            c._sample(c.watch_id, set())
            c._sample(c.watch_id, {'a'})
            clock.return_value += 10
            c._sample(c.watch_id, {'a'})
            c._dispatch.assert_not_called()
            c._sample(c.watch_id, set())
            c._sample(c.watch_id, {'a'})
            self.assertEqual(c._hud.show_countdown.call_count, 2)
            c._proceed()
            c._dispatch.assert_called_once_with('enter')

    def test_zero_and_silent_delays_respect_exact_timing(self):
        c = self._countdown_controller()
        rule = c.config['rules'][0]
        with patch.object(self.module, 'monotonic', return_value=100) as clock:
            rule.update(enter_popup=False, enter_ms=500)
            c._sample(c.watch_id, {'a'})
            clock.return_value += .5
            c.tick()
            c._dispatch.assert_called_once_with('enter')
            self.assertFalse(c._notify)
            c._dispatch.reset_mock()
            rule.update(enter_popup=True, enter_ms=0)
            c._sample(c.watch_id, set())
            c._sample(c.watch_id, {'a'})
            c._dispatch.assert_called_once_with('enter')
            c._hud.show_countdown.assert_not_called()

    def test_exit_countdown_reentry_and_cancel_release_record(self):
        c = self._countdown_controller()
        c.active = True
        c.journal.record = dict(phase='owned', before_raw=2, op_id='test')
        with patch.object(self.module.win_processes, 'current_mode', return_value=GAME):
            c._sample(c.watch_id, {'a'})
            c._sample(c.watch_id, set())
            self.assertEqual(c._countdown[0], 'exit')
            c._sample(c.watch_id, {'a'})
            self.assertIsNone(c._countdown)
            c._sample(c.watch_id, set())
            c._cancel_switch()
            self.assertIsNone(c.journal.record)
            c.tick()
            c._dispatch.assert_not_called()

    def test_enter_cancel_and_game_exit_stop_countdown(self):
        c = self._countdown_controller()
        with patch.object(self.module.win_processes, 'current_mode', return_value=DESKTOP):
            c._sample(c.watch_id, {'a'})
            c._sample(c.watch_id, set())
            self.assertIsNone(c._countdown)
            c._sample(c.watch_id, {'a'})
            c._cancel_switch()
            c._sample(c.watch_id, {'a'})
            self.assertIsNone(c._countdown)
            c._dispatch.assert_not_called()

    def test_real_animation_finishes_once_and_hover_blocks_dispatch(self):
        from PyQt6.QtCore import Qt
        from PyQt6.QtTest import QTest
        c = self.ctrl
        c.window.osd = Mock()
        hud = c._overlay()
        hud.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
        c.config['rules'][0]['enter_ms'] = 150
        with patch.object(c, '_dispatch') as send, patch.object(
                self.module.win_processes, 'current_mode', return_value=DESKTOP):
            c._sample(c.watch_id, {'a'})
            hud._pause_countdown()
            QTest.qWait(200)
            c.tick()
            send.assert_not_called()
            hud._countdown.resume()
            QTest.qWait(250)
            send.assert_called_once_with('enter')
            self.assertFalse(hud.isVisible())

    def test_prelaunch_immediate_after_hover_preserves_full_verify_budget(self):
        c = self._countdown_controller()
        with patch.object(self.module.win_processes, 'current_mode', return_value=DESKTOP), \
                patch.object(self.module, 'monotonic', return_value=100) as clock:
            c.run_pre_switch_launch('a')
            clock.return_value = 150
            c._proceed()
            self.assertEqual(c.launch[1], 162)
            c._dispatch.assert_called_once_with('enter')

    def test_result_is_silent_for_disabled_popup_and_manual_cancels_pending(self):
        c = self._countdown_controller()
        for notify in (False, True):
            c._notify = notify
            c._verify(GAME)
            now = c.verifying[1]
            with patch.object(self.module.win_processes, 'current_mode', return_value=GAME):
                c._check_display(now)
                c._check_display(now + .3)
            self.assertEqual(c._result_timer.isActive(), notify)
        c.begin_manual(False)
        self.assertFalse(c._result_timer.isActive())

    def test_shortcut_missing_before_prelaunch_does_not_switch(self):
        c = self.ctrl
        c.config['rules'][0]['launch_target'] = r'D:\Gone\game.lnk'
        with patch.object(self.module.os.path, 'isfile', return_value=False), patch.object(c, '_dispatch') as send:
            self.assertFalse(c.run_pre_switch_launch('a'))
            self.assertIn('找不到', c.last_status[0])
            send.assert_not_called()

    def test_auto_pair_reuses_connected_adb_and_preserves_launch(self):
        c = self.ctrl
        c.config['serialno'] = ''
        c.window.adb_connected = True
        with patch.object(c, '_dispatch') as send:
            self.assertTrue(c._maybe_auto_pair(100))
            send.assert_called_once_with('pair')
            self.assertFalse(c._maybe_auto_pair(101))
        c._pair_retry_at = 0
        c.window.adb_connected = False
        with patch.object(c, '_dispatch') as send:
            self.assertFalse(c._maybe_auto_pair(200))
            send.assert_not_called()

        c.window.adb_connected = True
        c._pair_auto = True
        c.busy = True
        c.launch = ('ignored', self.module.monotonic() + 100)
        c.grace = self.module.monotonic() + 100
        before_launch = c.launch
        with patch.object(self.module, 'update_settings', return_value=True), patch.object(c, 'tick'):
            c._done(('pair', c.generation, c._endpoint()),
                    dict(serialno='SN', model='MiTV-MFFU1', source='29'))
        self.assertEqual(c.config['serialno'], 'SN')
        self.assertEqual(c.config['source'], '29')
        self.assertIs(c.launch, before_launch)
        self.assertFalse(c.busy)

    def test_auto_pair_failure_is_silent_and_does_not_consume_write_retries(self):
        c = self.ctrl
        c._pair_auto = True
        c.busy = True
        status = c.last_status
        with patch.object(c, 'tick'):
            c._done(('pair', c.generation, c._endpoint()), ValueError('请确认显示器亮屏并使用 DP 输入'))
        self.assertEqual(c.last_status, status)
        self.assertEqual(c.failed_writes, 0)
        self.assertGreater(c._pair_retry_at, self.module.monotonic())

    def test_stale_waiting_connection_text_clears_when_adb_connected_and_idle(self):
        c = self.ctrl
        c.window.adb_connected = False
        c.presence.sample(set(), 0)
        with patch.object(self.module, 'monotonic', return_value=100):
            c.tick()
        self.assertEqual(c.last_status[0], '等待显示器连接')
        c.window.adb_connected = True
        with patch.object(self.module, 'monotonic', return_value=101):
            c.tick()
        self.assertEqual(c.last_status[0], '已连接，等待游戏启动')
        # playing is None (initial presence before first sample) also clears stale text.
        from mimonitor_toolbox.program320_core import Presence
        c.presence = Presence()
        c._status('等待显示器连接')
        with patch.object(self.module, 'monotonic', return_value=102):
            c.tick()
        self.assertEqual(c.last_status[0], '已连接，等待游戏启动')
        # Meaningful result messages are not overwritten.
        c._status('已恢复原显示模式')
        with patch.object(self.module, 'monotonic', return_value=120):
            c.tick()
        self.assertEqual(c.last_status[0], '已恢复原显示模式')

    def test_idle_quit(self):
        done = Mock()
        self.ctrl.request_quit(done)
        self.ctrl.request_quit(done)
        done.assert_called_once()
        self.window.tray_icon.showMessage.assert_not_called()

    def test_read_only_config_does_not_change_running_rules(self):
        original = self.ctrl.config
        with patch.object(self.module, 'update_settings', return_value=False):
            self.ctrl.toggle_pause()
            self.assertIs(self.ctrl.config, original)
            self.assertIn('无法保存', self.ctrl.last_status[0])

    def test_unavailable_source_never_counts_as_failed_write(self):
        c = self.ctrl
        c.journal.record = {'before_raw': 2, 'op_id': 'previous', 'phase': 'owned'}
        c.previous_op = 'previous'
        for _ in range(4):
            c._done(('enter', c.generation, c._endpoint()), ValueError('wrong source'))
        self.assertFalse(c.hold)
        self.assertEqual(c.failed_writes, 0)

    def test_socket_requires_complete_known_format(self):
        from mimonitor_toolbox.app import _handle_single_instance_socket
        from PyQt6.QtCore import QObject, pyqtSignal

        class Socket(QObject):
            readyRead = pyqtSignal()
            disconnected = pyqtSignal()
            data = b''

            def read(self, limit):
                chunk, self.data = self.data[:limit], self.data[limit:]
                return chunk

            def bytesAvailable(self):
                return len(self.data)

            def close(self):
                pass

        window = Mock()
        for suffix in (b'b\n', b'../evil\n', b'x' * 256, b'\xff\n'):
            sock = Socket()
            _handle_single_instance_socket(sock, window)
            sock.data = b'play320:a'
            sock.readyRead.emit()
            sock.data = suffix
            sock.readyRead.emit()
            sock.disconnected.emit()
        window._program320_controller.run_pre_switch_launch.assert_called_once_with('ab')
        window.show_and_raise.assert_not_called()
        window._program320_controller.run_pre_switch_launch.return_value = False
        sock = Socket()
        sock.data = b'play320:ab\n'
        _handle_single_instance_socket(sock, window)
        window.show_and_raise.assert_called_once_with()

    def test_drain_timeout(self):
        done = Mock()
        self.ctrl.busy = True
        with patch.object(self.module, 'QTimer') as timer:
            self.ctrl.request_quit(done)
            self.ctrl.request_quit(done)
            done.assert_not_called()
            timer.singleShot.assert_called_once_with(4000, self.ctrl._finish_quit)
            self.ctrl._finish_quit()
            self.ctrl._finish_quit()
            done.assert_called_once()

    def test_deferred_enter_invalidated_by_manual_or_endpoint(self):
        c = self.ctrl
        for event in ('manual', 'endpoint', 'sleep', 'unknown', 'disconnect'):
            c.presence.sample({'a'}, 0)
            with patch.object(self.module.threading, 'Thread') as thread, patch.object(
                    self.module.win_processes, 'current_mode', return_value=DESKTOP):
                c._dispatch('enter')
                run = thread.call_args.kwargs['target']
                if event == 'manual':
                    c.begin_manual(False)
                elif event == 'endpoint':
                    self.window.adb.endpoint_generation += 1
                elif event == 'sleep':
                    c.suspend(True)
                elif event == 'disconnect':
                    self.window._connection_intent_generation = 1
                else:
                    c._sample(c.watch_id, None)
                with patch.object(c, 'tick'):
                    run()
                self.window.adb.shell.assert_not_called()
                c.suspended = self.window._manual_320_pending = False

    def test_expired_launch_cancels_waiting_device_operation(self):
        c = self.ctrl
        c.launch = ('steam://rungameid/7', 12)
        with patch.object(self.module.threading, 'Thread') as thread, patch.object(
                self.module.win_processes, 'current_mode', return_value=DESKTOP), patch.object(
                self.module, 'monotonic', return_value=13):
            c._dispatch('enter')
            thread.call_args.kwargs['target']()
            self.window.adb.shell.assert_not_called()

    def _simulate_switch(self, mode, result, *, launch=False, restore=False, countdown=False):
        c = self.ctrl
        self.window.osd = Mock()
        self.window.osd.isVisible.return_value = False
        hud = c._hud = Mock()
        rule = c.config['rules'][0]
        rule.update(enter_ms=5000 if countdown else 0, exit_ms=0)
        with patch.object(self.module.threading, 'Thread') as thread, patch.object(
                self.module.win_processes, 'current_mode', return_value=mode), patch.object(
                c.port, 'switch', side_effect=[result]) as switch:
            if launch:
                self.assertTrue(c.run_pre_switch_launch('a'))
            elif restore:
                c.endpoint = c._endpoint()
                c.active = True
                c.journal.record = dict(before_raw=2, phase='owned', op_id='test')
                c._sample(c.watch_id, {'a'})
                c._sample(c.watch_id, set())
            else:
                c._sample(c.watch_id, {'a'})
            if countdown:
                hud.show_countdown.assert_called_once()
                thread.assert_not_called()
                c._proceed()
            thread.return_value.start.assert_called_once()
            thread.call_args.kwargs['target']()
            switch.assert_called_once()
        return hud

    def test_zero_delay_switching_until_two_confirmations(self):
        hud = self._simulate_switch(DESKTOP, ('active', None))
        hud.show_switching.assert_called_once_with('a.exe · 游戏启动', '正在切换至 1080P 320Hz')
        c = self.ctrl
        hud.reset_mock()
        with patch.object(self.module.win_processes, 'current_mode', return_value=GAME):
            now = c.verifying[1]
            c._check_display(now)
            hud.stop.assert_not_called()
            c._check_display(now + .3)
            hud.stop.assert_called_once()
            self.assertTrue(c._result_timer.isActive())

    def test_prelaunch_proceed_shows_switching_before_launch(self):
        with patch.object(self.module.os, 'startfile', create=True) as start:
            hud = self._simulate_switch(DESKTOP, ('active', None), launch=True, countdown=True)
            hud.show_switching.assert_called_once_with('a.exe · 预切启动', '正在切换至 1080P 320Hz')
            now = self.ctrl.verifying[1]
            with patch.object(self.module.win_processes, 'current_mode', return_value=GAME):
                self.ctrl._check_display(now)
                start.assert_not_called()
                self.ctrl._check_display(now + .3)
                start.assert_called_once()

    def test_exit_switching_with_independent_popup_and_disconnect(self):
        self.ctrl.config['rules'][0]['enter_popup'] = False
        hud = self._simulate_switch(GAME, ('idle', DESKTOP), restore=True)
        hud.show_switching.assert_called_once_with('a.exe · 退出', '正在恢复至 4K 160Hz')
        hud.reset_mock()
        self.window.adb_connected = False
        self.ctrl.tick()
        hud.stop.assert_called()

    def test_already_in_mode_suppresses_both_notifications(self):
        hud = self._simulate_switch(GAME, ('active', None))
        hud.show_switching.assert_not_called()
        now = self.ctrl.verifying[1]
        with patch.object(self.module.win_processes, 'current_mode', return_value=GAME):
            self.ctrl._check_display(now)
            self.ctrl._check_display(now + .3)
        self.assertFalse(self.ctrl._result_timer.isActive())

    def test_disabled_exit_popup_silences_failure(self):
        self.ctrl.config['rules'][0]['exit_popup'] = False
        hud = self._simulate_switch(GAME, OSError('disconnected'), restore=True)
        hud.show_switching.assert_not_called()
        hud.show_result.assert_not_called()

    def test_switch_error_replaces_switching(self):
        hud = self._simulate_switch(DESKTOP, OSError('disconnected'))
        hud.show_switching.assert_called_once()
        hud.show_result.assert_called_once_with('a.exe · 游戏启动', '切换未确认')

    def test_event_titles_follow_ready_game_and_last_exit(self):
        c = self.ctrl
        c.config['rules'].append(dict(id='b', exe='Other.exe', enter_ms=5000))
        c.endpoint = c._endpoint()
        with patch.object(self.module, 'monotonic', return_value=100) as clock, patch.object(
                self.module.threading, 'Thread'), patch.object(self.module.win_processes, 'current_mode', return_value=GAME):
            c._sample(c.watch_id, {'a', 'b'})
            self.assertEqual(c.operation_title, 'a.exe · 游戏启动')
            c._sample(c.watch_id, {'b'})
            c._done(('enter', c.generation, c.endpoint), ('active', None))
            self.assertEqual(c.verify_title, 'a.exe · 游戏启动')
            c.journal.record = {'before_raw': 2, 'op_id': 'test'}
            clock.return_value = 110
            c._sample(c.watch_id, set())
            clock.return_value = 117
            c.tick()
            self.assertEqual(c.operation_title, 'Other.exe · 退出')

    def test_infinite_wait_only_ends_for_target_then_exit_delay_applies(self):
        c = self.ctrl
        c.endpoint = c._endpoint()
        c.active = True
        c.config['launch_wait_s'] = 0
        c.config['rules'].append(dict(id='b', exe='Other.exe', enter_ms=0))
        c.journal.record = {'before_raw': 2, 'op_id': 'test'}
        with patch.object(self.module, 'monotonic', return_value=100) as clock, patch.object(
                self.module.os, 'startfile', create=True), patch.object(
                self.module.win_processes, 'current_mode', return_value=GAME), patch.object(c, '_dispatch') as send:
            c.run_pre_switch_launch('a')
            self.assertEqual(c.verify_title, 'a.exe · 预切启动')
            c.tick()
            clock.return_value = 101
            c.tick()
            clock.return_value = 9000
            c._sample(c.watch_id, {'b'})
            self.assertIn('无限等待', c.wait_text)
            c._sample(c.watch_id, {'a'})
            self.assertFalse(c.grace)
            self.assertFalse(c.wait_text)
            c._sample(c.watch_id, set())
            send.assert_not_called()
            clock.return_value += 6
            c.tick()
            send.assert_called_once_with('restore')

    def test_wait_timeout_and_cancel_do_not_add_exit_delay(self):
        c = self.ctrl
        c.endpoint = c._endpoint()
        c.launch_id = 'a'
        c.journal.record = {'before_raw': 2, 'op_id': 'test'}
        for cancel in (False, True):
            with patch.object(self.module, 'monotonic', return_value=100) as clock, patch.object(c, '_dispatch') as send:
                c.active = True
                c.grace = 101
                c.presence.sample(set(), 100)
                c.tick()
                self.assertIn('剩余 1 秒', c.wait_text)
                if cancel:
                    c.cancel_wait()
                else:
                    clock.return_value = 101
                    c.tick()
                send.assert_called_once_with('restore')
                self.assertFalse(c.wait_text)
                self.assertNotIn('退出', c.exit_title)

    def test_launch_only_after_two_distinct_samples_and_grace(self):
        c = self.ctrl
        c.endpoint = c._endpoint()
        c.active = True
        c.presence.sample(set(), 0)
        with patch.object(self.module, 'monotonic', return_value=100) as clock, patch.object(
                self.module.os, 'startfile', create=True) as launch, patch.object(
                self.module.win_processes, 'current_mode', return_value=GAME), patch.object(c, '_dispatch') as send:
            c.run_pre_switch_launch('a')
            c.tick()
            c.tick()
            launch.assert_not_called()
            clock.return_value = 101
            c.tick()
            launch.assert_called_once_with('steam://rungameid/7')
            send.assert_not_called()
            self.assertTrue(c.active)
            self.assertEqual(c.grace, 281)

    def test_pre_switch_launches_exe_directly_without_shortcut(self):
        c = self.ctrl
        exe = r'C:\Games\Game\a.exe'
        c.config['rules'][0]['launch_target'] = ''
        c.config['rules'][0]['exe_path'] = exe
        c.endpoint = c._endpoint()
        c.active = True
        with patch.object(self.module, 'monotonic', return_value=100) as clock, patch.object(
                self.module.os.path, 'isfile', return_value=True), patch.object(
                self.module.subprocess, 'Popen') as popen, patch.object(
                self.module.os, 'startfile', create=True) as startfile, patch.object(
                self.module.win_processes, 'current_mode', return_value=GAME):
            c.run_pre_switch_launch('a')
            clock.return_value = 101
            c.tick()
            clock.return_value = 101.5
            c.tick()
        popen.assert_called_once_with([exe], cwd=r'C:\Games\Game')
        startfile.assert_not_called()

    def test_pre_switch_refuses_unknown_or_missing_exe_before_switching(self):
        c = self.ctrl
        c.config['rules'][0]['launch_target'] = ''
        c.config['rules'][0]['exe_path'] = ''
        with patch.object(self.module.win_processes, 'find_exe_location', return_value=''), patch.object(
                c, '_dispatch') as send:
            c.run_pre_switch_launch('a')
            self.assertIsNone(c.launch)
            self.assertIn('自动查找没找到 a.exe', c.last_status[0])
        c.config['rules'][0]['exe_path'] = r'C:\Gone\a.exe'
        with patch.object(self.module.os.path, 'isfile', return_value=False), patch.object(c, '_dispatch') as send:
            c.run_pre_switch_launch('a')
            self.assertIsNone(c.launch)
            self.assertIn('找不到程序文件', c.last_status[0])
            send.assert_not_called()

    def test_pre_switch_remembers_running_process_path(self):
        c = self.ctrl
        exe = r'D:\Games\a.exe'
        c.config['rules'][0]['launch_target'] = ''
        c.config['rules'][0]['exe_path'] = ''
        with patch.object(self.module.win_processes, 'find_exe_location', return_value=exe), patch.object(
                self.module, 'update_settings') as save, patch.object(
                self.module.os.path, 'isfile', return_value=True), patch.object(c, 'tick'):
            self.assertTrue(c.run_pre_switch_launch('a'))
        self.assertEqual(c.config['rules'][0]['exe_path'], exe)
        self.assertEqual(c.launch[0], exe)
        save.assert_called_once()

    def test_no_launch_on_timeout(self):
        c = self.ctrl
        c.endpoint = c._endpoint()
        c.active = True
        with patch.object(self.module, 'monotonic', return_value=10) as clock, patch.object(
                self.module.os, 'startfile', create=True) as launch, patch.object(
                self.module.win_processes, 'current_mode', return_value=DESKTOP):
            c.run_pre_switch_launch('a')
            clock.return_value = 23
            c.tick()
            self.assertIsNone(c.launch)
            launch.assert_not_called()
